"""2.32.0 over HTTP (admins): the review queue, "🛡 כללי סינון", full scans, search everywhere, joining."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from . import features
from .accuracy import ACTIONS, SIGNALS


class DecideReq(BaseModel):
    approve: bool
    title: str = ""
    movie_id: int = 0


class RuleReq(BaseModel):
    code: str
    action: str


class OnReq(BaseModel):
    on: bool


class LinkReq(BaseModel):
    link: str


def register(app, hub_of, admin_user) -> None:
    def need(key: str) -> None:
        if not features.on(key):
            raise HTTPException(404, "התכונה כבויה כרגע")

    @app.get("/api/admin/review")
    async def review(request: Request, kind: str = "movie", offset: int = 0, user: dict = Depends(admin_user)):
        need("movie_accuracy")
        acc = hub_of(request).acc
        return {"items": acc.pending("song" if kind == "song" else "movie", 30, max(0, offset)), "counts": acc.counts()}

    @app.post("/api/admin/review/{rid}")
    async def decide(rid: int, body: DecideReq, request: Request, user: dict = Depends(admin_user)):
        need("movie_accuracy")
        try:
            return await hub_of(request).acc.apply(rid, user["id"], body.approve, body.title.strip()[:200], body.movie_id)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/api/admin/filter-rules")
    async def rules(request: Request, user: dict = Depends(admin_user)):
        need("movie_accuracy")
        acc = hub_of(request).acc
        hi, lo = acc.limits()
        return {"rules": acc.rules(), "signals": {k: {"he": v[0], "protected": v[2]} for k, v in SIGNALS.items()},
                "actions": ACTIONS, "accept": hi, "reject": lo}

    @app.put("/api/admin/filter-rules")
    async def set_rule(body: RuleReq, request: Request, user: dict = Depends(admin_user)):
        need("movie_accuracy")
        try:
            return {"rules": hub_of(request).acc.set_rule(body.code, body.action)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/admin/fullscan")
    async def fullscan(request: Request, user: dict = Depends(admin_user)):
        need("full_scan_groups")
        hub = hub_of(request)
        from .tguser import store as tgstore
        chosen = set(hub.g2.fullscan_groups())
        return {"groups": [{"id": g["chat_id"], "title": g["title"], "on": g["chat_id"] in chosen, **hub.g2.fullscan_state(g["chat_id"])}
                           for g in tgstore.groups(hub.db)]}

    @app.post("/api/admin/fullscan/{chat_id}")
    async def set_fullscan(chat_id: int, body: OnReq, request: Request, user: dict = Depends(admin_user)):
        need("full_scan_groups")
        return {"groups": hub_of(request).g2.set_fullscan(chat_id, body.on)}

    @app.post("/api/admin/fullscan-start")
    async def start_fullscan(request: Request, user: dict = Depends(admin_user)):
        need("full_scan_groups")
        hub = hub_of(request)
        jobs = [hub.g2.start_fullscan(user["id"], c).id for c in hub.g2.fullscan_groups() if not hub.g2.fullscan_state(c)["complete"]]
        return {"jobs": jobs}

    @app.get("/api/admin/search-everywhere")
    async def search_everywhere(request: Request, q: str = "", user: dict = Depends(admin_user)):
        need("ondemand_search")
        if len(q.strip()) < 2:
            raise HTTPException(400, "כתבו לפחות 2 אותיות")
        res = await hub_of(request).g2.search(q.strip()[:80])
        return {"items": [{k: v for k, v in r.items() if k != "msg"} for r in res]}

    @app.post("/api/admin/join-queue")
    async def join_link(body: LinkReq, request: Request, user: dict = Depends(admin_user)):
        need("auto_join")
        link = body.link.strip()
        if "t.me/" not in link:
            raise HTTPException(400, "זה לא קישור לקבוצה בטלגרם")
        hub_of(request).g2.approve(link if link.startswith("http") else "https://" + link)
        return {"ok": True}

    @app.get("/api/admin/groups-rank")
    async def rank(request: Request, user: dict = Depends(admin_user)):
        need("search_counters")
        return {"groups": hub_of(request).g2.rank()}
