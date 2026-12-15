"""Wave 10 over HTTP: what the bot's Android apps ask for, and the 📱 part of the panel."""
from __future__ import annotations

import collections
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import features


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


class LogReq(BaseModel):
    msg: str
    stack: str = ""
    page: str = ""
    version: str = ""
    model: str = ""


class TokenReq(BaseModel):
    token: str
    app: str = ""
    platform: str = "android"


class PushCfgReq(BaseModel):
    google_services: str | None = None
    service_account: str | None = None


class PushReq(BaseModel):
    title: str
    text: str
    target: str = "all"
    url: str = ""


_hits: dict = collections.defaultdict(collections.deque)


def _limited(key: str, per_min: int = 30) -> bool:
    q, now = _hits[key], time.time()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= per_min:
        return True
    q.append(now)
    return False


def register(app, hub_of, current_user, admin_user) -> None:
    X = lambda r: hub_of(r).apkx  # noqa: E731

    @app.get("/api/app/apps")
    async def apps(request: Request):
        """apk_update_check / apk_force_update: the newest build of each of the bot's apps (and the oldest allowed)."""
        need("apk_update_check", "apk_force_update")
        return X(request).app_info()

    @app.post("/api/client-log")
    async def client_log(body: LogReq, request: Request):
        """apk_crash_report: an error in a page of the app (no sign-in needed: it can happen before it)."""
        need("apk_crash_report")
        c = getattr(request, "client", None)
        ip = (getattr(c, "host", "") if c else "") or request.headers.get("x-forwarded-for", "?")
        if _limited("log:" + ip):
            raise HTTPException(429, "יותר מדי דיווחים")
        X(request).client_log(0, body.msg, body.stack, body.page, body.version, body.model)
        return {"ok": True}

    @app.post("/api/app/push-token")
    async def push_token(body: TokenReq, request: Request, user: dict = Depends(current_user)):
        need("apk_push_fcm")
        try:
            X(request).save_token(user["id"], body.token, body.app, body.platform)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.get("/.well-known/assetlinks.json")
    async def assetlinks(request: Request):
        """apk_deep_links: Android checks this file before it opens our links straight in the app."""
        return JSONResponse(X(request).assetlinks(), headers={"Cache-Control": "public, max-age=3600"})

    # ------------------------------------------------------------ the panel
    @app.get("/api/admin/apkx")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        from .apk_x import KEYS_10, NATIVE
        x = X(request)
        on = {k: features.on(k) for k in KEYS_10}
        out = {"on": on, "native_keys": sorted(NATIVE), "bot_apps": x.bot_apps(), "native_changed": x.native_changed()}
        if on["apk_crash_report"]:
            out["errors"] = x.client_errors(30)
        if on["apk_push_fcm"]:
            out["push"] = x.push_status()
        if on["apk_update_check"] or on["apk_force_update"]:
            out["versions"] = x.versions()
        return out

    @app.delete("/api/admin/apkx/errors")
    async def clear(request: Request, user: dict = Depends(admin_user)):
        need("apk_crash_report")
        X(request).clear_errors()
        return {"ok": True}

    @app.put("/api/admin/apkx/push-config")
    async def push_cfg(body: PushCfgReq, request: Request, user: dict = Depends(admin_user)):
        need("apk_push_fcm")
        x = X(request)
        try:
            if body.google_services is not None:
                x.set_google_services(body.google_services)
            if body.service_account is not None:
                x.set_service_account(body.service_account)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return x.push_status()

    @app.post("/api/admin/push")
    async def push(body: PushReq, request: Request, user: dict = Depends(admin_user)):
        need("apk_push_fcm")
        if not body.title.strip() or not body.text.strip():
            raise HTTPException(400, "חסרים כותרת או טקסט")
        try:
            return await X(request).push(body.title, body.text, body.target, body.url)
        except RuntimeError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/admin/apkx/rebuild")
    async def rebuild(request: Request, user: dict = Depends(admin_user)):
        """A new version of each of the bot's apps, with the native switches that are on now."""
        hub = hub_of(request)
        x = X(request)
        started = []
        for a in x.bot_apps():
            try:
                tid = hub.apk.start_task(a["user_id"], a["kind"], lambda progress, a=a: hub.apk.bot_app(a["user_id"], a["kind"], progress=progress))
                started.append({"app": a["name"], "task": tid})
            except Exception as e:  # noqa: BLE001
                started.append({"app": a["name"], "error": str(e)[:200]})
        if any("task" in s for s in started):
            x.mark_built()
        return {"started": started}
