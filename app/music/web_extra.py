"""Wave 5 HTTP API (music). Every route checks its switch."""
from __future__ import annotations

import asyncio

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from .. import features
from .extras import MOODS


class NameReq(BaseModel):
    name: str = ""


class TrackRef(BaseModel):
    track_id: int


class OrderReq(BaseModel):
    order: list[int]


class TagReq(BaseModel):
    track_id: int
    tag: str
    on: bool = True


class MarkReq(BaseModel):
    track_id: int
    sec: int
    label: str = ""


class ArtistReq(BaseModel):
    artist: str
    on: bool = True


class TextReq(BaseModel):
    text: str


class LinesReq(BaseModel):
    track_id: int
    lines: list[str]


class AlbumReq(BaseModel):
    album_id: int


def need(k: str) -> None:
    if not features.on(k):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, current_user, admin_user) -> None:
    X = lambda request: hub_of(request).music.x  # noqa: E731

    def bad(e):
        raise HTTPException(400, str(e))

    @app.get("/api/music/me")
    async def m_me(request: Request, user: dict = Depends(current_user)):
        hub = hub_of(request)
        x = hub.music.x
        out = {"rows": x.home_rows(user["id"]), "moods": {k: v[0] for k, v in MOODS.items()} if features.on("mood_playlists") else {},
               "playlists": x.mine(user["id"]) if features.on("user_playlists") else [], "tags": x.tags(user["id"]) if features.on("song_tags") else [],
               "last_playlist": x.last_playlist(user["id"]) if features.on("quick_add_playlist") else 0}
        if features.on("listen_stats"):
            out["stats"] = x.stats(user["id"])
        if features.on("music_quota_view"):
            out["quota"] = hub.music.access(user["id"])
        return out

    @app.post("/api/music/playlists")
    async def pl_new(body: NameReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"id": X(request).create(user["id"], body.name)}
        except ValueError as e:
            bad(e)

    @app.get("/api/music/my/{pid}")
    async def pl_get(pid: int, request: Request, sort: str = "", user: dict = Depends(current_user)):
        need("user_playlists")
        try:
            return X(request).items(user["id"], pid, sort)
        except ValueError as e:
            bad(e)

    @app.post("/api/music/my/{pid}/rename")
    async def pl_rename(pid: int, body: NameReq, request: Request, user: dict = Depends(current_user)):
        need("user_playlists")
        try:
            X(request).rename(user["id"], pid, body.name)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/music/my/{pid}/add")
    async def pl_add(pid: int, body: TrackRef, request: Request, user: dict = Depends(current_user)):
        need("user_playlists")
        try:
            return {"pos": X(request).add(user["id"], pid, body.track_id)}
        except ValueError as e:
            bad(e)

    @app.post("/api/music/my/{pid}/remove")
    async def pl_remove(pid: int, body: TrackRef, request: Request, user: dict = Depends(current_user)):
        need("user_playlists")
        try:
            X(request).remove(user["id"], pid, body.track_id)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/music/my/{pid}/order")
    async def pl_order(pid: int, body: OrderReq, request: Request, user: dict = Depends(current_user)):
        need("playlist_drag_order")
        try:
            X(request).reorder(user["id"], pid, body.order)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/music/my/{pid}/share")
    async def pl_share(pid: int, request: Request, user: dict = Depends(current_user)):
        if not (features.on("playlist_share") or features.on("collab_playlist")):
            raise HTTPException(404, "התכונה כבויה כרגע")
        try:
            tok = X(request).share(user["id"], pid)
        except ValueError as e:
            bad(e)
        bot = await hub_of(request).bot_username()
        return {"token": tok, "link": f"https://t.me/{bot}?start=pl_{tok}" if bot else ""}

    @app.get("/api/music/shared/{token}")
    async def pl_shared(token: str, request: Request, user: dict = Depends(current_user)):
        need("playlist_share")
        try:
            s = X(request).shared(token)
        except ValueError as e:
            bad(e)
        return {"name": s["name"], "tracks": [X(request).view(r, user["id"]) for r in s["rows"]], "collab": features.on("collab_playlist")}

    @app.post("/api/music/shared/{token}/save")
    async def pl_save(token: str, request: Request, user: dict = Depends(current_user)):
        need("playlist_share")
        try:
            return {"id": X(request).save_shared(user["id"], token)}
        except ValueError as e:
            bad(e)

    @app.post("/api/music/shared/{token}/join")
    async def pl_join(token: str, request: Request, user: dict = Depends(current_user)):
        need("collab_playlist")
        try:
            return {"id": X(request).join(user["id"], token)}
        except ValueError as e:
            bad(e)

    @app.get("/api/music/track/{tid}/more")
    async def t_more(tid: int, request: Request, user: dict = Depends(current_user)):
        x = X(request)
        out = {}
        if features.on("song_in_playlists"):
            out["in"] = x.containing(user["id"], tid)
        if features.on("song_tags"):
            out["tags"] = x.tags(user["id"], tid)
        if features.on("song_bookmarks"):
            out["bookmarks"] = x.bookmarks(user["id"], tid)
        if features.on("song_info_card"):
            try:
                out["info"] = await x.info(tid)
            except ValueError:
                pass
        return out

    @app.post("/api/music/tags")
    async def t_tag(body: TagReq, request: Request, user: dict = Depends(current_user)):
        need("song_tags")
        try:
            return {"tags": X(request).tag(user["id"], body.track_id, body.tag, body.on)}
        except ValueError as e:
            bad(e)

    @app.get("/api/music/tags/{tag}")
    async def t_bytag(tag: str, request: Request, user: dict = Depends(current_user)):
        need("song_tags")
        return {"tracks": X(request).by_tag(user["id"], tag)}

    @app.post("/api/music/bookmarks")
    async def t_mark(body: MarkReq, request: Request, user: dict = Depends(current_user)):
        need("song_bookmarks")
        try:
            return {"items": X(request).bookmark(user["id"], body.track_id, body.sec, body.label)}
        except ValueError as e:
            bad(e)

    @app.delete("/api/music/bookmarks/{bid}")
    async def t_unmark(bid: int, request: Request, user: dict = Depends(current_user)):
        X(request).del_bookmark(user["id"], bid)
        return {"ok": True}

    @app.post("/api/music/follow")
    async def a_follow(body: ArtistReq, request: Request, user: dict = Depends(current_user)):
        need("follow_artist")
        try:
            return {"on": X(request).follow(user["id"], body.artist, body.on)}
        except ValueError as e:
            bad(e)

    @app.get("/api/music/follow")
    async def a_follows(request: Request, artist: str = "", user: dict = Depends(current_user)):
        need("follow_artist")
        return {"on": X(request).follows(user["id"], artist)}

    @app.get("/api/music/radio")
    async def radio(request: Request, artist_id: int = 0, tid: int = 0, user: dict = Depends(current_user)):
        if not (features.on("radio_mode") or features.on("autoplay_similar")):
            raise HTTPException(404, "התכונה כבויה כרגע")
        return {"tracks": await X(request).radio(user["id"], artist_id or None, tid or None)}

    @app.get("/api/music/mood/{mood}")
    async def mood(mood: str, request: Request, user: dict = Depends(current_user)):
        need("mood_playlists")
        return {"title": MOODS.get(mood, ("",))[0], "playlists": await X(request).mood(user["id"], mood)}

    @app.get("/api/music/lyrics-search")
    async def lyr_search(request: Request, q: str = "", user: dict = Depends(current_user)):
        need("lyrics_search")
        return {"tracks": await X(request).lyrics_search(q, user["id"])}

    @app.post("/api/music/lyrics-translate")
    async def lyr_tr(body: LinesReq, request: Request, user: dict = Depends(current_user)):
        need("lyrics_translate")
        hub_of(request).rate_limit(user["id"])
        try:
            return {"lines": await X(request).translate(body.track_id, body.lines)}
        except ValueError as e:
            bad(e)
        except Exception:  # noqa: BLE001 - no AI provider
            raise HTTPException(503, "אין כרגע מודל AI זמין לתרגום")

    @app.post("/api/music/ai-playlist")
    async def ai_pl(body: TextReq, request: Request, user: dict = Depends(current_user)):
        need("ai_playlist")
        hub_of(request).rate_limit(user["id"])
        try:
            return await X(request).ai_playlist(user["id"], body.text)
        except ValueError as e:
            bad(e)
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "אין כרגע מודל AI זמין")

    @app.post("/api/music/album-download")
    async def album_dl(body: AlbumReq, request: Request, user: dict = Depends(current_user)):
        """download_album: every song of the album is fetched (if needed) and sent to the chat, one by one."""
        need("download_album")
        hub = hub_of(request)
        mu = hub.music
        alb = await mu.dz.album(body.album_id)
        tracks = (alb.get("tracks") or [])[:40]
        if not tracks:
            raise HTTPException(404, "האלבום ריק")

        async def run():
            for t in tracks:
                try:
                    row = mu.upsert_deezer(t)
                    await mu.ensure(user["id"], row["id"])
                    for _ in range(90):
                        r = mu.row(row["id"])
                        if r["status"] in ("ready", "failed"):
                            break
                        await asyncio.sleep(2)
                    if mu.row(row["id"])["status"] == "ready":
                        await mu.send_to_chat(user["id"], row["id"])
                except Exception:  # noqa: BLE001 - one song does not stop the album
                    pass
        t = asyncio.create_task(run())
        request.app.state.tasks.add(t)
        t.add_done_callback(request.app.state.tasks.discard)
        return {"ok": True, "count": len(tracks)}

    @app.get("/api/music/peaks/{tid}")
    async def peaks(tid: int, request: Request, user: dict = Depends(current_user)):
        need("waveform_seek")
        try:
            return {"peaks": await X(request).peaks(tid)}
        except ValueError as e:
            raise HTTPException(404, str(e))

    # ------------------------------------------------------------ admin
    @app.get("/api/admin/music/tools")
    async def tools(request: Request, user: dict = Depends(admin_user)):
        x = X(request)
        return {"duplicates": x.duplicates() if features.on("duplicate_songs") else [],
                "failed": x.failed() if features.on("failed_songs_log") else [],
                "song_of_week": x.song_of_week() if features.on("song_of_week") else None}

    @app.post("/api/admin/music/merge")
    async def merge(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("duplicate_songs")
        return {"removed": X(request).merge(body.text)}

    @app.post("/api/admin/music/retry")
    async def retry(body: TrackRef, request: Request, user: dict = Depends(admin_user)):
        need("failed_songs_log")
        X(request).retry(body.track_id)
        return {"ok": True}

    @app.post("/api/admin/music/song-of-week")
    async def sotw(body: TrackRef, request: Request, user: dict = Depends(admin_user)):
        need("song_of_week")
        X(request).set_song_of_week(body.track_id)
        return {"ok": True}
