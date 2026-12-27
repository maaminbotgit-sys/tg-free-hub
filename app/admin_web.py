"""Wave 7 B over HTTP: the "🛠 כלים" tab of the admin panel. Every route checks its switch."""
from __future__ import annotations

import base64
import os
import tempfile

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import features


class OnReq(BaseModel):
    on: bool = True
    note: str = ""


class ValReq(BaseModel):
    value: str = ""


class PermReq(BaseModel):
    feature: str
    allow: bool | None = None


class QuotaReq(BaseModel):
    downloads: int | None = None
    songs: int | None = None


class BcReq(BaseModel):
    text: str
    target: str = "all"
    send: bool = False


class TplReq(BaseModel):
    name: str
    text: str


class TextReq(BaseModel):
    key: str
    text: str = ""


class BrandReq(BaseModel):
    name: str = ""
    color: str = ""
    welcome: str = ""


class BannerReq(BaseModel):
    text: str = ""
    hours: float = 0


class OffReq(BaseModel):
    off: list[str] = []


class BudgetReq(BaseModel):
    usd: float = 0


class FileReq(BaseModel):
    data: str            # base64 of the backup (.db)


class JsonReq(BaseModel):
    data: dict


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, admin_user) -> None:
    X = lambda r: hub_of(r).admin  # noqa: E731

    def owner(request: Request, user: dict) -> None:
        if not hub_of(request).is_owner(user["id"]):
            raise HTTPException(403, "רק לבעלים של הבוט")

    def bad(e):
        raise HTTPException(400, str(e))

    @app.get("/api/admin/x")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        x = X(request)
        keys = ("live_dashboard", "users_panel", "user_block", "per_feature_permission", "personal_quota", "roles", "catalog_editor",
                "review_lists", "music_library_panel", "stores_panel", "ai_costs_panel", "monthly_ai_budget", "broadcast", "broadcast_templates",
                "reports_panel", "zero_result_searches", "audit_log", "device_sessions", "login_attempts", "version_rollback_ui",
                "daily_auto_backup", "restore_from_panel", "live_log", "health_check_page", "restart_button", "branding", "edit_all_texts",
                "admin_notify_prefs", "admin_search_everything", "settings_import_export", "announcement_banner", "usage_heatmap",
                "top_users_board", "db_browser")
        on = {k: features.on(k) for k in keys}
        out: dict = {"on": on, "owner": hub_of(request).is_owner(user["id"])}
        if on["live_dashboard"]:
            out["dashboard"] = x.dashboard()
        if on["branding"]:
            out["branding"] = x.branding()
        if on["announcement_banner"]:
            out["banner"] = x.banner()
        if on["edit_all_texts"]:
            out["texts"] = x.texts()
        if on["admin_notify_prefs"]:
            out["notify"] = x.notify_prefs()
        if on["broadcast"]:
            out["broadcasts"] = x.bcs()
        if on["broadcast_templates"]:
            out["templates"] = x.templates()
        if on["monthly_ai_budget"] or on["ai_costs_panel"]:
            out["ai"] = x.ai_costs()
        if on["stores_panel"]:
            out["stores"] = x.stores()
        if on["version_rollback_ui"]:
            sd = hub_of(request).selfdev
            out["versions"] = {"active": sd.active_label(), "list": [{k: v for k, v in x.items() if k != "files"} for x in sd.store.list()[-15:]]}
        return out

    # ------------------------------------------------------------ users
    @app.get("/api/admin/users")
    async def users(request: Request, q: str = "", user: dict = Depends(admin_user)):
        need("users_panel")
        return {"items": X(request).users(q[:60])}

    @app.get("/api/admin/users/{uid}")
    async def user_card(uid: int, request: Request, user: dict = Depends(admin_user)):
        need("users_panel")
        try:
            return X(request).user_card(uid)
        except ValueError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/admin/users/{uid}/block")
    async def block(uid: int, body: OnReq, request: Request, user: dict = Depends(admin_user)):
        try:
            X(request).block(uid, body.on, body.note)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/users/{uid}/role")
    async def role(uid: int, body: ValReq, request: Request, user: dict = Depends(admin_user)):
        owner(request, user)
        try:
            return {"role": X(request).set_role(uid, body.value)}
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/users/{uid}/perm")
    async def perm(uid: int, body: PermReq, request: Request, user: dict = Depends(admin_user)):
        try:
            X(request).set_perm(uid, body.feature, body.allow)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/users/{uid}/quota")
    async def quota(uid: int, body: QuotaReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return X(request).set_quota(uid, body.downloads, body.songs)
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/users/{uid}/note")
    async def note(uid: int, body: ValReq, request: Request, user: dict = Depends(admin_user)):
        X(request).set_note(uid, body.value)
        return {"ok": True}

    @app.post("/api/admin/sessions/{tid}/revoke")
    async def revoke(tid: str, request: Request, user: dict = Depends(admin_user)):
        need("device_sessions")
        X(request).revoke(tid)
        return {"ok": True}

    @app.get("/api/admin/security")
    async def security(request: Request, user: dict = Depends(admin_user)):
        out = {}
        if features.on("audit_log"):
            out["audit"] = X(request).audits(100)
        if features.on("login_attempts"):
            out["attempts"] = X(request).attempts()
        if features.on("device_sessions"):
            out["sessions"] = X(request).sessions()
        if not out:
            raise HTTPException(404, "התכונה כבויה כרגע")
        return out

    # ------------------------------------------------------------ content
    @app.get("/api/admin/catalog")
    async def catalog(request: Request, q: str = "", user: dict = Depends(admin_user)):
        need("catalog_editor")
        return {"items": X(request).titles(q[:80])}

    @app.post("/api/admin/catalog/{mid}/hide")
    async def hide(mid: int, body: OnReq, request: Request, user: dict = Depends(admin_user)):
        need("catalog_editor")
        hub_of(request).movies.hide(mid, body.on)
        return {"ok": True}

    @app.get("/api/admin/review")
    async def review(request: Request, kind: str = "", offset: int = 0, user: dict = Depends(admin_user)):
        if kind:
            # 2.51.4: the review queue (תור הבדיקה) asks with ?kind=. Its own route (v232_web) has the same path and is
            # registered later, so it was never reached: the queue said "התכונה כבויה כרגע" because of review_lists.
            if not features.on("movie_accuracy"):
                raise HTTPException(404, "התכונה כבויה כרגע (movie_accuracy)")
            acc = hub_of(request).acc
            return {"items": acc.pending("song" if kind == "song" else "movie", 30, max(0, offset)), "counts": acc.counts()}
        need("review_lists")
        return X(request).review()

    @app.get("/api/admin/songs")
    async def songs(request: Request, q: str = "", status: str = "", user: dict = Depends(admin_user)):
        need("music_library_panel")
        return {"items": X(request).songs(q[:60], status[:10])}

    @app.post("/api/admin/songs/{tid}/delete")
    async def song_del(tid: int, request: Request, user: dict = Depends(admin_user)):
        need("music_library_panel")
        X(request).delete_song(tid)
        return {"ok": True}

    # ------------------------------------------------------------ messages
    @app.post("/api/admin/broadcast")
    async def bc(body: BcReq, request: Request, user: dict = Depends(admin_user)):
        try:
            bid = X(request).bc_create(body.text, body.target, user["id"])
            if body.send:
                X(request).bc_start(bid)
        except ValueError as e:
            bad(e)
        return {"id": bid}

    @app.post("/api/admin/broadcast/{bid}/send")
    async def bc_send(bid: int, request: Request, user: dict = Depends(admin_user)):
        try:
            X(request).bc_start(bid)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.get("/api/admin/broadcast/{bid}")
    async def bc_get(bid: int, request: Request, user: dict = Depends(admin_user)):
        r = hub_of(request).db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
        if not r:
            raise HTTPException(404, "לא נמצא")
        return dict(r)

    @app.post("/api/admin/templates")
    async def tpl(body: TplReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"id": X(request).save_template(body.name, body.text)}
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/templates/{tid}/delete")
    async def tpl_del(tid: int, request: Request, user: dict = Depends(admin_user)):
        X(request).del_template(tid)
        return {"ok": True}

    @app.post("/api/admin/texts")
    async def texts(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        try:
            X(request).set_text(body.key, body.text)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/branding")
    async def brand(body: BrandReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return X(request).set_branding(body.name, body.color, body.welcome)
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/banner")
    async def banner(body: BannerReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return X(request).set_banner(body.text, body.hours)
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/notify-prefs")
    async def notify(body: OffReq, request: Request, user: dict = Depends(admin_user)):
        need("admin_notify_prefs")
        X(request).set_notify_prefs(body.off)
        return {"ok": True}

    # ------------------------------------------------------------ reports
    @app.get("/api/admin/reports")
    async def reports(request: Request, user: dict = Depends(admin_user)):
        x = X(request)
        out = {}
        if features.on("reports_panel"):
            out.update(x.reports())
        if features.on("zero_result_searches"):
            out["zero"] = x.zero_results()
        if features.on("usage_heatmap"):
            out["heatmap"] = x.heatmap()
        if features.on("top_users_board"):
            out["top_users"] = x.top_users()
        if not out:
            raise HTTPException(404, "התכונה כבויה כרגע")
        return out

    @app.post("/api/admin/ai-budget")
    async def budget(body: BudgetReq, request: Request, user: dict = Depends(admin_user)):
        need("monthly_ai_budget")
        hub_of(request).db.meta_set("ai_budget", str(max(0.0, body.usd)))
        return {"budget": max(0.0, body.usd), "over": X(request).over_budget()}

    @app.get("/api/admin/search")
    async def search(request: Request, q: str = "", user: dict = Depends(admin_user)):
        need("admin_search_everything")
        return X(request).search_all(q[:80])

    # ------------------------------------------------------------ the system
    @app.get("/api/admin/health")
    async def health(request: Request, user: dict = Depends(admin_user)):
        need("health_check_page")
        return {"checks": await X(request).health()}

    @app.get("/api/admin/log")
    async def log(request: Request, level: str = "", q: str = "", user: dict = Depends(admin_user)):
        need("live_log")
        return {"items": X(request).log(level, q[:60])}

    @app.post("/api/admin/restart")
    async def restart(request: Request, user: dict = Depends(admin_user)):
        need("restart_button")
        owner(request, user)
        import asyncio
        bot = request.app.state.bot
        asyncio.get_running_loop().call_later(0.5, lambda: asyncio.ensure_future(bot.remote.restart(user["id"])))
        return {"ok": True}

    @app.post("/api/admin/rollback")
    async def rollback(body: ValReq, request: Request, user: dict = Depends(admin_user)):
        need("version_rollback_ui")
        owner(request, user)
        msg = await hub_of(request).selfdev.rollback(user["id"], body.value)
        return {"message": msg}

    @app.post("/api/admin/restore")
    async def restore(body: FileReq, request: Request, user: dict = Depends(admin_user)):
        need("restore_from_panel")
        owner(request, user)
        hub = hub_of(request)
        try:
            data = base64.b64decode(body.data.split(",", 1)[-1])
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "הקובץ לא תקין")
        if not (data[:16].startswith(b"SQLite format 3") or data[:2] == b"\x1f\x8b") or len(data) > 60 * 2**20:
            raise HTTPException(400, "זה לא קובץ גיבוי של הבוט")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "restore.db")
            with open(p, "wb") as f:
                f.write(data)
            try:
                stats = hub.db.restore_from(p)
            except Exception as e:  # noqa: BLE001
                raise HTTPException(400, f"השחזור נכשל: {e}")
        await hub.selfdev.boot()
        return {"ok": True, "stats": stats}

    @app.get("/api/admin/settings/export")
    async def s_export(request: Request, user: dict = Depends(admin_user)):
        need("settings_import_export")
        import json
        return Response(content=json.dumps(X(request).export_settings(), ensure_ascii=False, indent=1).encode("utf-8"),
                        media_type="application/json", headers={"Content-Disposition": 'attachment; filename="hub-settings.json"'})

    @app.post("/api/admin/settings/import")
    async def s_import(body: JsonReq, request: Request, user: dict = Depends(admin_user)):
        need("settings_import_export")
        owner(request, user)
        return X(request).import_settings(body.data, user["id"])

    @app.get("/api/admin/db")
    async def db_tables(request: Request, user: dict = Depends(admin_user)):
        need("db_browser")
        owner(request, user)
        return {"tables": X(request).tables()}

    @app.get("/api/admin/db/{table}")
    async def db_rows(table: str, request: Request, offset: int = 0, q: str = "", user: dict = Depends(admin_user)):
        need("db_browser")
        owner(request, user)
        try:
            return X(request).rows(table, offset, 50, q[:60])
        except ValueError as e:
            raise HTTPException(404, str(e))
