"""Wave 7 A over HTTP: the admin's groups screen (ranking, pause, priority, schedules, blacklist, rules, dry runs, reports)."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from . import features
from .tguser.history import HistoryError
from .tguser.manager import TgUserError


class ConfReq(BaseModel):
    paused: bool | None = None
    priority: int | None = None
    every: str | None = None


class BlockReq(BaseModel):
    kind: str
    value: int
    note: str = ""


class RuleReq(BaseModel):
    chat_id: int
    target: int
    min_mb: int = 0


class RefReq(BaseModel):
    ref: str


def register(app, hub_of, admin_user) -> None:
    G = lambda r: hub_of(r).groups  # noqa: E731

    def bad(e):
        raise HTTPException(400, str(e))

    @app.get("/api/admin/groups/x")
    async def groups_x(request: Request, q: str = "", user: dict = Depends(admin_user)):
        g = G(request)
        on = {k: features.on(k) for k in ("group_ranking", "group_search_name", "group_last_info", "scheduled_scan", "group_pause",
                                          "group_priority", "group_blacklist", "group_health", "scan_dry_run", "scan_report",
                                          "channel_forward_rules", "store_health_check")}
        out = {"on": on, "groups": g.groups(q[:60])}
        if on["group_blacklist"]:
            out["blacklist"] = g.blacklist()
        if on["channel_forward_rules"]:
            out["rules"] = g.rules()
        if on["scan_report"]:
            out["runs"] = g.runs(20)
        if on["store_health_check"]:
            import json
            out["store_health"] = json.loads(hub_of(request).db.meta_get("store_health", "") or "{}")
        return out

    @app.post("/api/admin/groups/{cid}/conf")
    async def conf(cid: int, body: ConfReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return G(request).set_conf(cid, **{k: v for k, v in body.model_dump().items() if v is not None})
        except ValueError as e:
            bad(e)

    @app.get("/api/admin/groups/ranking")
    async def ranking(request: Request, refresh: int = 0, user: dict = Depends(admin_user)):
        try:
            return {"items": await G(request).ranking(bool(refresh))}
        except (ValueError, TgUserError, HistoryError) as e:
            bad(e)

    @app.post("/api/admin/groups/dry")
    async def dry(body: RefReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return await G(request).dry_run(body.ref)
        except (ValueError, TgUserError) as e:
            bad(e)

    @app.post("/api/admin/blacklist")
    async def block(body: BlockReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"id": G(request).block(body.kind, body.value, body.note)}
        except ValueError as e:
            bad(e)

    @app.delete("/api/admin/blacklist/{bid}")
    async def unblock(bid: int, request: Request, user: dict = Depends(admin_user)):
        G(request).unblock(bid)
        return {"ok": True}

    @app.post("/api/admin/forward-rules")
    async def rule(body: RuleReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"id": G(request).add_rule(body.chat_id, body.target, body.min_mb)}
        except ValueError as e:
            bad(e)

    @app.delete("/api/admin/forward-rules/{rid}")
    async def unrule(rid: int, request: Request, user: dict = Depends(admin_user)):
        G(request).del_rule(rid)
        return {"ok": True}

    @app.post("/api/admin/stores/health")
    async def store_health(request: Request, user: dict = Depends(admin_user)):
        try:
            return await G(request).store_health()
        except (ValueError, TgUserError) as e:
            bad(e)
