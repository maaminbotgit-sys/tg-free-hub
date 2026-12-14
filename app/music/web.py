"""/api/music/* for web/music.html, and /api/prefs/download (the download defaults, shared with the bot).

Playing streams the song from Telegram through the server without saving it anywhere (no disk, and the phone is
told not to keep it). Downloading happens only from the download button, in the format the user picked."""
import os
import shutil

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from .. import prefs as dlprefs
from ..media.common import MediaError
from . import match, youtube
from .deezer import DeezerError
from .service import MusicError
from .stream import disposition, parse_range, sliced

MIME = {"mp3": "audio/mpeg", "m4a": "audio/mp4", "opus": "audio/ogg"}


class TrackReq(BaseModel):
    track_id: int | None = None
    deezer_id: int | None = None
    yt_id: str | None = None
    prefetch: bool = False


class IdReq(BaseModel):
    track_id: int


class ImportReq(BaseModel):
    url: str


class DownloadReq(BaseModel):
    track_id: int
    fmt: str | None = None
    bitrate: int | None = None


class PrefsReq(BaseModel):
    video: str | None = None
    audio: str | None = None
    bitrate: int | None = None
    ask: bool | None = None


class MusicAdminReq(BaseModel):
    youtube: str | None = None
    quota: int | None = None
    max_quality: str | None = None


def register(app, hub_of, current_user) -> None:
    def mu(request: Request):
        return hub_of(request).music

    def fail(e: Exception):
        raise HTTPException(400, str(e))

    def track_list(request, tracks, uid):
        return mu(request).annotate(tracks, uid)

    # ------------------------------------------------------------------ browsing
    @app.get("/api/music/home")
    async def music_home(request: Request, user: dict = Depends(current_user)):
        return await mu(request).home(user["id"])

    @app.get("/api/music/search")
    async def music_search(request: Request, q: str = "", user: dict = Depends(current_user)):
        m, q = mu(request), q.strip()[:120]
        if not q:
            return {"library": [], "tracks": [], "artists": [], "albums": [], "catalog": True}
        out = {"library": m.library_search(q, user["id"], 8), "tracks": [], "artists": [], "albums": [], "catalog": True}
        try:
            out["tracks"] = track_list(request, await m.dz.search_tracks(q, 25), user["id"])
            out["artists"] = await m.dz.search_artists(q, 8)
            out["albums"] = await m.dz.search_albums(q, 8)
        except DeezerError:
            out["catalog"] = False
        return out

    @app.get("/api/music/youtube")
    async def music_youtube(request: Request, q: str = "", user: dict = Depends(current_user)):
        m = mu(request)
        if not m.access(user["id"])["youtube"]:
            raise HTTPException(403, "חיפוש ביוטיוב לא זמין לך.")
        try:
            res = [r for r in await youtube.search(q.strip()[:120], 12) if match.is_song_like(r, q)][:10]
        except MediaError as e:
            fail(e)
        known = {}
        for r in res:
            row = m.db.one("SELECT * FROM music_tracks WHERE yt_id=? ORDER BY status='ready' DESC LIMIT 1", (r["id"],))
            if row:
                known[r["id"]] = m.view(row, user["id"])
        return {"results": [{**r, "yt_id": r["id"], "track": known.get(r["id"])} for r in res]}

    @app.get("/api/music/genre/{gid}")
    async def music_genre(gid: int, request: Request, user: dict = Depends(current_user)):
        try:
            ch = await mu(request).dz.chart(gid, 40)
        except DeezerError as e:
            fail(e)
        ch["tracks"] = track_list(request, ch["tracks"], user["id"])
        return ch

    @app.get("/api/music/artist/{aid}")
    async def music_artist(aid: int, request: Request, user: dict = Depends(current_user)):
        try:
            a = await mu(request).dz.artist(aid)
        except DeezerError as e:
            fail(e)
        a["tracks"] = track_list(request, a["tracks"], user["id"])
        return a

    @app.get("/api/music/album/{alb}")
    async def music_album(alb: int, request: Request, user: dict = Depends(current_user)):
        try:
            a = await mu(request).dz.album(alb)
        except DeezerError as e:
            fail(e)
        a["tracks"] = track_list(request, a["tracks"], user["id"])
        return a

    @app.get("/api/music/dzplaylist/{pid}")
    async def music_dzplaylist(pid: int, request: Request, user: dict = Depends(current_user)):
        try:
            p = await mu(request).dz.playlist(pid)
        except DeezerError as e:
            fail(e)
        p["tracks"] = track_list(request, p["tracks"], user["id"])
        return p

    # ------------------------------------------------------------------ playing
    @app.post("/api/music/play")
    async def music_play(body: TrackReq, request: Request, user: dict = Depends(current_user)):
        m, uid = mu(request), user["id"]
        try:
            r = await m.resolve(body.deezer_id, body.yt_id, body.track_id)
            v = await m.ensure(uid, r["id"])
        except MusicError as e:
            fail(e)
        out = {"track": v, "url": ""}
        if v["ready"]:
            out["url"] = m.stream_url(v["id"], uid)
            if not body.prefetch:
                m.played(uid, v["id"])
        return out

    @app.get("/api/music/tracks")
    async def music_tracks(request: Request, ids: str = "", user: dict = Depends(current_user)):
        m = mu(request)
        want = [int(x) for x in ids.split(",") if x.strip().isdigit()][:100]
        rows = [m.db.one("SELECT * FROM music_tracks WHERE id=?", (i,)) for i in want]
        return {"tracks": [m.view(r, user["id"]) for r in rows if r]}

    @app.post("/api/music/like")
    async def music_like(body: TrackReq, request: Request, user: dict = Depends(current_user)):
        m = mu(request)
        try:
            r = await m.resolve(body.deezer_id, body.yt_id, body.track_id)
            return {"liked": m.toggle_like(user["id"], r["id"]), "track_id": r["id"]}
        except MusicError as e:
            fail(e)

    @app.get("/api/music/lyrics/{tid}")
    async def music_lyrics(tid: int, request: Request, user: dict = Depends(current_user)):
        m = mu(request)
        try:
            r = m.row(tid)
        except MusicError as e:
            raise HTTPException(404, str(e))
        try:
            return await m.lyrics.get(r)
        except Exception:  # noqa: BLE001 - the lyrics service is down: the song still plays
            raise HTTPException(503, "מאגר המילים לא זמין כרגע. נסו שוב בעוד רגע.")

    @app.post("/api/music/send")
    async def music_send(body: IdReq, request: Request, user: dict = Depends(current_user)):
        try:
            await mu(request).send_to_chat(user["id"], body.track_id)
        except MusicError as e:
            fail(e)
        return {"ok": True}

    @app.post("/api/music/download")
    async def music_download(body: DownloadReq, request: Request, user: dict = Depends(current_user)):
        m, uid = mu(request), user["id"]
        try:
            r = m.row(body.track_id)
        except MusicError as e:
            fail(e)
        if r["status"] != "ready":
            raise HTTPException(409, "השיר עוד לא מוכן להורדה.")
        p = dlprefs.get(hub_of(request), uid)
        fmt = body.fmt if body.fmt in dlprefs.AUDIO_FORMATS else p["audio"]
        br = body.bitrate if body.bitrate in dlprefs.BITRATES else p["bitrate"]
        return {"url": m.download_url(r["id"], uid, fmt, br), "file_name": m.file_name(r, fmt), "fmt": fmt,
                "label": dlprefs.audio_label(fmt, br)}

    @app.get("/api/music/stream/{tid}")
    async def music_stream(tid: int, request: Request, u: int = 0, e: int = 0, t: str = ""):
        """No auth header on <audio>: the address carries a signature. Nothing is saved: no-store."""
        m = mu(request)
        if not m.check_sig("s", tid, u, e, t):
            raise HTTPException(403)
        try:
            r = m.row(tid)
            if r["status"] != "ready":
                raise HTTPException(409, "השיר עוד לא מוכן.")
            url, size = await m.tg_url(r)
        except MusicError as ex:
            raise HTTPException(404, str(ex))
        size = size or r["size"]
        try:
            span = parse_range(request.headers.get("range"), size) if size else None
        except ValueError:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        http = request.app.state.http
        up = await http.send(http.build_request("GET", url, headers={"Range": f"bytes={span[0]}-{span[1]}"} if span else {}),
                             stream=True)
        if up.status_code not in (200, 206):
            await up.aclose()
            raise HTTPException(502, "טלגרם לא החזירה את השיר.")
        head = {"Accept-Ranges": "bytes", "Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"}
        if span:
            start, end = span
            length = end - start + 1
            head.update({"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(length)})
            chunks = sliced(up.aiter_bytes(), 0 if up.status_code == 206 else start, length)
            status = 206
        else:
            if size:
                head["Content-Length"] = str(size)
            chunks, status = up.aiter_bytes(), 200

        async def body():
            try:
                async for c in chunks:
                    yield c
            finally:
                await up.aclose()
        return StreamingResponse(body(), status_code=status, headers=head, media_type=r["mime"] or "audio/mp4")

    @app.get("/api/music/dl/{tid}")
    async def music_dl(tid: int, request: Request, u: int = 0, e: int = 0, t: str = "", f: str = "m4a", b: int = 192):
        m = mu(request)
        if f not in dlprefs.AUDIO_FORMATS or b not in dlprefs.BITRATES or not m.check_sig("d", tid, u, e, t, f"{f}-{b}"):
            raise HTTPException(403)
        try:
            r = m.row(tid)
            url, size = await m.tg_url(r)
        except MusicError as ex:
            raise HTTPException(404, str(ex))
        name = m.file_name(r, f)
        head = {"Content-Disposition": disposition(name), "Cache-Control": "no-store, private"}
        http = request.app.state.http
        if f == (r["ext"] or "m4a"):                  # the stored file as it is
            up = await http.send(http.build_request("GET", url), stream=True)
            if up.status_code != 200:
                await up.aclose()
                raise HTTPException(502, "טלגרם לא החזירה את השיר.")
            if size:
                head["Content-Length"] = str(size)
            m.downloaded(u, tid, f)

            async def body():
                try:
                    async for c in up.aiter_bytes():
                        yield c
                finally:
                    await up.aclose()
            return StreamingResponse(body(), headers=head, media_type=MIME.get(f, "application/octet-stream"))
        work = m._workdir()                           # converted for this download only, deleted right after
        try:
            async with m.convert_sem:
                src = os.path.join(work, "src." + (r["ext"] or "m4a"))
                async with http.stream("GET", url, timeout=120) as up:
                    if up.status_code != 200:
                        raise HTTPException(502, "טלגרם לא החזירה את השיר.")
                    with open(src, "wb") as fh:
                        async for c in up.aiter_bytes():
                            fh.write(c)
                cover = None
                raw = await m._cover_bytes(r["cover"])
                if raw:
                    cover = os.path.join(work, "cover.jpg")
                    with open(cover, "wb") as fh:
                        fh.write(raw)
                out = await youtube.tag(src, os.path.join(work, "out." + f), {"title": r["title"], "artist": r["artist"],
                                                                              "album": r["album"]}, cover, f, b)
        except MediaError:
            shutil.rmtree(work, ignore_errors=True)
            raise HTTPException(500, "ההמרה נכשלה. נסו פורמט אחר.")
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        m.downloaded(u, tid, f)
        from starlette.background import BackgroundTask
        return FileResponse(out, media_type=MIME.get(f, "application/octet-stream"), headers=head,
                            background=BackgroundTask(shutil.rmtree, work, True))

    # ------------------------------------------------------------------ library
    @app.get("/api/music/library")
    async def music_library(request: Request, user: dict = Depends(current_user)):
        m, uid = mu(request), user["id"]
        return {"likes": m.likes(uid), "playlists": m.playlists(uid), "recent": m.recents(uid, 30), "stats": m.stats()}

    @app.get("/api/music/playlist/{pid}")
    async def music_playlist(pid: int, request: Request, user: dict = Depends(current_user)):
        try:
            return mu(request).playlist(user["id"], pid)
        except MusicError as e:
            raise HTTPException(404, str(e))

    @app.delete("/api/music/playlist/{pid}")
    async def music_playlist_delete(pid: int, request: Request, user: dict = Depends(current_user)):
        mu(request).delete_playlist(user["id"], pid)
        return {"ok": True}

    @app.post("/api/music/import")
    async def music_import(body: ImportReq, request: Request, user: dict = Depends(current_user)):
        return {"task": mu(request).start_import(user["id"], body.url.strip()[:500])}

    @app.get("/api/music/tasks/{tid}")
    async def music_task(tid: str, request: Request, user: dict = Depends(current_user)):
        try:
            return mu(request).task(user["id"], tid)
        except MusicError as e:
            raise HTTPException(404, str(e))

    # ------------------------------------------------------------------ settings
    @app.get("/api/prefs/download")
    async def prefs_get(request: Request, user: dict = Depends(current_user)):
        return dlprefs.view(hub_of(request), user["id"])

    @app.post("/api/prefs/download")
    async def prefs_set(body: PrefsReq, request: Request, user: dict = Depends(current_user)):
        ch = {k: v for k, v in body.model_dump().items() if v is not None}
        try:
            dlprefs.set_(hub_of(request), user["id"], **ch)
        except ValueError as e:
            fail(e)
        return dlprefs.view(hub_of(request), user["id"])

    @app.get("/api/music/admin")
    async def music_admin(request: Request, user: dict = Depends(current_user)):
        if not user["is_admin"]:
            raise HTTPException(403, "למנהלים בלבד")
        hub = hub_of(request)
        return {"store": hub.music.store(), "youtube": hub.s.music_youtube, "quota": hub.s.music_daily_quota,
                "max_quality": hub.s.dl_max_quality, "stats": hub.music.stats()}

    @app.post("/api/music/admin")
    async def music_admin_set(body: MusicAdminReq, request: Request, user: dict = Depends(current_user)):
        if not user["is_admin"]:
            raise HTTPException(403, "למנהלים בלבד")
        remote = request.app.state.bot.remote
        try:
            if body.youtube is not None:
                remote.apply_setting("music_youtube", body.youtube)
            if body.quota is not None:
                remote.apply_setting("music_daily_quota", str(body.quota))
            if body.max_quality is not None:
                remote.apply_setting("dl_max_quality", body.max_quality)
        except ValueError as e:
            fail(e)
        return await music_admin(request, user)
