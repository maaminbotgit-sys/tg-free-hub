"""The owner's settings over HTTP (2.31.0): visible genres and who may see 18+. Every call checks, on the server,
that the caller is the owner (restrict.is_owner) - an admin, even the main admin, gets 403."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from .movies import genres as G
from .restrict import ADULT_GENRE, AUDIENCES


class GenreReq(BaseModel):
    genre: int
    hidden_for: list[str] = []


class TitlesReq(BaseModel):
    on: bool


class AdultReq(BaseModel):
    uids: list[int] = []


class MarkReq(BaseModel):
    movie_id: int
    flags: int | None = None


def register(app, hub_of, current_user) -> None:
    def owner(request: Request, user: dict) -> object:
        hub = hub_of(request)
        if not hub.restrict.is_owner(user["id"]) or user.get("viewer"):
            raise HTTPException(403, "רק הבעלים יכול לראות ולשנות את ההגדרה הזו")
        return hub

    @app.get("/api/owner/settings")
    async def settings(request: Request, user: dict = Depends(current_user)):
        hub = owner(request, user)
        r = hub.restrict
        rules = r.genre_rules()
        counts = {x["genre"]: x["n"] for x in hub.db.q("SELECT genre, COUNT(*) n FROM movie_genres GROUP BY genre")}
        return {"audiences": AUDIENCES, "titles_too": r.titles_too(), "adult_allowed": sorted(r.adult_allowed()),
                "genres": [{"id": g, "name": n, "hidden_for": rules.get(g, []), "count": counts.get(g, 0)}
                           for g, n in G.NAMES.items() if g != ADULT_GENRE]}

    @app.put("/api/owner/genres")
    async def set_genre(body: GenreReq, request: Request, user: dict = Depends(current_user)):
        hub = owner(request, user)
        if body.genre not in G.NAMES or body.genre == ADULT_GENRE:
            raise HTTPException(400, "ז'אנר לא מוכר")
        rules = hub.restrict.set_genre(user["id"], body.genre, [a for a in body.hidden_for if a in AUDIENCES])
        return {"ok": True, "hidden_for": rules.get(body.genre, [])}

    @app.put("/api/owner/titles-too")
    async def titles_too(body: TitlesReq, request: Request, user: dict = Depends(current_user)):
        hub = owner(request, user)
        hub.restrict.set_titles_too(user["id"], body.on)
        return {"ok": True, "titles_too": hub.restrict.titles_too()}

    @app.put("/api/owner/adult")
    async def adult(body: AdultReq, request: Request, user: dict = Depends(current_user)):
        hub = owner(request, user)
        return {"ok": True, "adult_allowed": sorted(hub.restrict.set_adult_allowed(user["id"], body.uids[:200]))}

    @app.post("/api/owner/mark")
    async def mark(body: MarkReq, request: Request, user: dict = Depends(current_user)):
        hub = owner(request, user)
        if not hub.db.one("SELECT 1 FROM movies WHERE id=?", (body.movie_id,)):
            raise HTTPException(404, "הכותר לא נמצא")
        return {"ok": True, "rflags": hub.restrict.mark(user["id"], body.movie_id, body.flags)}
