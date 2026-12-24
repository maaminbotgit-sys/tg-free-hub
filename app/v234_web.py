"""2.34.0 over HTTP: every genre, our own categories, actor pages, the owner's Asian sections, the phone's copy of the
catalog, groups of chosen genres, the background copy."""
from __future__ import annotations

import asyncio

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import features
from .movies import genres as G
from .movies.cats import CatError


class CatReq(BaseModel):
    name: str
    words: list[str] = []
    chats: list[int] = []


class CatMarkReq(BaseModel):
    movie_id: int
    val: int | None = None


class MirrorReq(BaseModel):
    genres: list[int] = []


def register(app, hub_of, current_user, admin_user) -> None:
    def need(key: str) -> None:
        if not features.on(key):
            raise HTTPException(404, "התכונה כבויה כרגע")

    @app.get("/api/movies/genres-all")
    async def genres_all(request: Request, user: dict = Depends(current_user)):
        """Every TMDB genre (movies and TV) and our own categories, with how many titles each has for this viewer."""
        hub = hub_of(request)
        counts = {g["id"]: g["count"] for g in await asyncio.to_thread(hub.movies.genre_counts)}
        hidden = hub.restrict.hidden_genres(user["id"])
        out = []
        # 2.39.0 (a): every TMDB genre from the table (27 today; a new one shows up by itself), ORDER first, the rest by
        # how many titles; local genres and our categories after them. No ceiling.
        known = [g for g in G.ORDER if g in G.ALL_TMDB or g >= G.LOCAL_MIN]
        rest = sorted((g for g in G.ALL_TMDB if g not in known), key=lambda g: (-counts.get(g, 0), g))
        local = [g for g in G.ORDER if g >= G.LOCAL_MIN and g not in known]
        for g in known + rest + local + sorted(G.CUSTOM):
            if g in hidden or g == G.ADULT_ID or g in G.ADULT_IDS or any(x["id"] == g for x in out) or not G.name(g):
                continue
            out.append({"id": g, "name": G.name(g), "count": counts.get(g, 0),
                        "kind": "custom" if g in G.CUSTOM else ("ours" if g >= 90000 else "tmdb")})
        if hub.restrict.is_owner(user["id"]) and counts.get(G.ADULT_ID):
            out.append({"id": G.ADULT_ID, "name": G.name(G.ADULT_ID), "count": counts[G.ADULT_ID], "kind": "owner"})
        ad = getattr(hub, "adult", None)                  # 2.39.0 (ט): last, for @yy15yy26 only
        if ad is not None and features.on("adult_module") and ad.visible_uid(user["id"]):
            out.append({"id": G.ADULT_PARENT, "name": G.name(G.ADULT_PARENT), "count": counts.get(G.ADULT_PARENT, 0), "kind": "adult"})
        return {"items": out, "combo": features.on("genre_combo"), "tmdb_total": len(G.ALL_TMDB)}

    @app.get("/api/movies/person/{pid}/full")
    async def person_full(pid: int, request: Request, user: dict = Depends(current_user)):
        need("actor_pages")
        return await hub_of(request).cats.person_full(pid, user["id"])

    @app.get("/api/movies/asia")
    async def asia(request: Request, user: dict = Depends(current_user)):
        try:
            return hub_of(request).cats.asia(user["id"])
        except PermissionError:
            raise HTTPException(404, "לא נמצא") from None

    @app.get("/api/movies/index")
    async def phone_index(request: Request, since: float = 0, epoch: str = "", user: dict = Depends(current_user)):
        need("phone_catalog")
        hub = hub_of(request)
        data = await asyncio.to_thread(hub.mindex.build, since, epoch)
        body = hub.mindex.pack(data)
        return Response(body, media_type="application/json",
                        headers={"Content-Encoding": "gzip", "Cache-Control": "private, no-store", "Vary": "Authorization"})

    # ------------------------------------------------------------------ the admin: categories
    @app.get("/api/admin/categories")
    async def cats_list(request: Request, user: dict = Depends(admin_user)):
        need("custom_categories")
        hub = hub_of(request)
        groups = [{"id": r["chat_id"], "title": r["title"]} for r in hub.db.q("SELECT chat_id, title FROM tg_groups ORDER BY title")]
        return {"items": hub.cats.all(), "groups": groups}

    @app.post("/api/admin/categories")
    async def cats_add(body: CatReq, request: Request, user: dict = Depends(admin_user)):
        need("custom_categories")
        try:
            return hub_of(request).cats.save(None, body.name, body.words, body.chats)
        except CatError as e:
            raise HTTPException(400, str(e)) from e

    @app.put("/api/admin/categories/{cid}")
    async def cats_put(cid: int, body: CatReq, request: Request, user: dict = Depends(admin_user)):
        need("custom_categories")
        try:
            return hub_of(request).cats.save(cid, body.name, body.words, body.chats)
        except CatError as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/admin/categories/{cid}")
    async def cats_del(cid: int, request: Request, user: dict = Depends(admin_user)):
        need("custom_categories")
        hub_of(request).cats.delete(cid)
        return {"ok": True}

    @app.post("/api/admin/categories/{cid}/mark")
    async def cats_mark(cid: int, body: CatMarkReq, request: Request, user: dict = Depends(admin_user)):
        need("custom_categories")
        hub_of(request).cats.mark(cid, body.movie_id, body.val)
        return {"ok": True}

    # ------------------------------------------------------------------ the admin: genre groups, background copy
    @app.get("/api/admin/genre-mirrors")
    async def mirrors(request: Request, user: dict = Depends(admin_user)):
        need("genre_mirror")
        hub = hub_of(request)
        hidden = hub.restrict.hidden_genres(0)
        gl = [g for g in hub.movies.genre_counts() if g["id"] not in hidden and g["id"] != G.ADULT_ID]
        out = []
        for m in hub.vault_posts.mirrors():
            n = hub.db.one("SELECT COUNT(*) c FROM vp_posts WHERE tkey=?", (f"m{m['chat_id']}",))["c"]
            w = hub.db.one("SELECT COUNT(*) c FROM vp_queue WHERE tkey=?", (f"m{m['chat_id']}",))["c"]
            out.append({**m, "posts": n, "waiting": w})
        return {"items": out, "genres": gl}

    @app.put("/api/admin/genre-mirrors/{cid}")
    async def mirror_put(cid: int, body: MirrorReq, request: Request, user: dict = Depends(admin_user)):
        need("genre_mirror")
        vp = hub_of(request).vault_posts
        if not any(m["chat_id"] == cid for m in vp.mirrors()):
            raise HTTPException(404, "הקבוצה לא נמצאה")
        vp.set_mirror_genres(cid, body.genres)
        return {"ok": True, "queued": vp.fill_mirror(cid)}

    @app.delete("/api/admin/genre-mirrors/{cid}")
    async def mirror_del(cid: int, request: Request, user: dict = Depends(admin_user)):
        need("genre_mirror")
        hub = hub_of(request)
        hub.db.x("DELETE FROM genre_mirrors WHERE chat_id=?", (cid,))
        hub.db.x("DELETE FROM vp_queue WHERE tkey=?", (f"m{cid}",))
        return {"ok": True}

    @app.get("/api/admin/vault-copy")
    async def vault_copy(request: Request, user: dict = Depends(admin_user)):
        hub = hub_of(request)
        vc = hub.vault_copy
        return {"on": features.on("vault_bg_copy"), "today": vc.used_today(), "left": vc.left_today(), "waiting": vc.waiting(),
                "per_day": int(features.cfg("vault_bg_copy", "per_day", 300) or 300),
                "stickers": bool(hub.stickers.ids()), "owner_group": bool(hub.vault_posts.owner_group().get("chat_id"))}
