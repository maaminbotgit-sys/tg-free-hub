"""content_sources over HTTP: the admin's searchable list of his Telegram groups, with 🎬 / 🎵 switches."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from .jobs import JobError
from .sources import SourcesError
from .tguser.manager import TgUserError


class SourceReq(BaseModel):
    movies: bool | None = None
    music: bool | None = None
    full_history: bool = False          # 2.31.0: read every message of the group, not only its files


def register(app, hub_of, admin_user) -> None:
    def bad(e: Exception):
        raise HTTPException(400, str(e)) from e

    @app.get("/api/admin/sources")
    async def sources(request: Request, q: str = "", kind: str = "", refresh: int = 0, lite: int = 0, user: dict = Depends(admin_user)):
        hub = hub_of(request)
        if not hub.sources.enabled():
            raise HTTPException(404, "בחירת הקבוצות כבויה כרגע")
        try:
            return await hub.sources.state(q[:80], kind if kind in ("", "movies", "music", "groups", "channels") else "", bool(refresh), bool(lite))
        except (SourcesError, TgUserError) as e:
            bad(e)

    @app.post("/api/admin/sources/{chat_id}")
    async def set_source(chat_id: int, body: SourceReq, request: Request, user: dict = Depends(admin_user)):
        hub = hub_of(request)
        if not hub.sources.enabled():
            raise HTTPException(404, "בחירת הקבוצות כבויה כרגע")
        out = {}
        try:
            if body.movies is not None:
                out["movies"] = await hub.sources.set_movies(user["id"], chat_id, body.movies, body.full_history)
            if body.music is not None:
                out["music"] = await hub.sources.set_music(user["id"], chat_id, body.music)
        except (SourcesError, JobError, TgUserError) as e:
            bad(e)
        return out

    @app.get("/api/admin/running")
    async def running(request: Request, user: dict = Depends(admin_user)):
        """2.31.0 running_card: everything that runs and waits, with percents."""
        from .running import snapshot
        return snapshot(hub_of(request))

    @app.get("/api/admin/quick-features")
    async def quick_features(request: Request, user: dict = Depends(admin_user)):
        """2.30.0: the recent ideas in three groups, for the "✨ החדשים" card (switching goes through /features/bulk)."""
        from . import newdefaults
        return newdefaults.quick(hub_of(request))
