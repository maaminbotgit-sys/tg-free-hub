"""Wave 7 C + D over HTTP: more admin tools and statistics. Every route checks its switch."""
from __future__ import annotations

import asyncio
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import features


class KRReq(BaseModel):
    kind: str
    ref: str


class TagsReq(BaseModel):
    tags: list[str] = []


class FilterReq(BaseModel):
    scope: str
    name: str
    params: dict = {}


class BcEditReq(BaseModel):
    text: str = ""
    target: str = "all"


class AtReq(BaseModel):
    at: float


class TextReq(BaseModel):
    text: str = ""
    version: str = ""


class BulkReq(BaseModel):
    ids: list[int] = []
    action: str
    value: str | None = None


class ReplReq(BaseModel):
    find: str
    replace: str = ""
    regex: bool = False
    apply: bool = False


class WinReq(BaseModel):
    feature: str
    days: str = "0123456"
    start: int = 0
    end: int = 1440
    remove: bool = False


class OnReq(BaseModel):
    on: bool = True


class TplReq(BaseModel):
    data: dict = {}


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, admin_user) -> None:
    M = lambda r: hub_of(r).more  # noqa: E731

    def bad(e):
        raise HTTPException(400, str(e))

    @app.get("/api/admin/more")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        m = M(request)
        keys = ("admin_home_cards", "admin_todo_queue", "admin_user_lookup", "admin_user_card", "admin_user_notes", "admin_user_tags",
                "targeted_broadcast", "scheduled_broadcast", "broadcast_drafts", "broadcast_preview", "broadcast_progress", "purge_blocked_users",
                "jobs_board", "scan_history", "catalog_diff", "bulk_edit", "bulk_find_replace", "saved_filters", "review_mark_seen",
                "release_notes_admin", "link_health_scan", "log_download", "view_as_user", "time_based_access", "demo_mode", "new_user_template",
                "admin_quick_actions", "admin_id_search", "top_watched", "peak_hours", "retention_chart", "join_source", "top_searches",
                "wanted_no_file", "send_success_rate", "cost_per_user", "weekly_trends", "monthly_report_export", "hide_user_ids")
        on = {k: features.on(k) for k in keys}
        out: dict = {"on": on}
        if on["admin_user_tags"] or on["targeted_broadcast"]:
            out["tags"] = m.all_tags()
        if on["targeted_broadcast"]:
            out["targets"] = m.TARGETS
        if on["broadcast_drafts"] or on["scheduled_broadcast"]:
            out["drafts"] = m.drafts()
        if on["purge_blocked_users"]:
            out["inactive"] = m.inactive_count()
        if on["admin_quick_actions"]:
            from .admin_more import QUICK
            out["quick"] = QUICK
        if on["demo_mode"]:
            out["demo"] = m.demo_on(user["id"])
        if on["new_user_template"]:
            out["template"] = m.template()
        if on["release_notes_admin"]:
            out["notes"] = m.notes()
        if on["time_based_access"]:
            out["windows"] = m.windows()
        if on["saved_filters"]:
            out["filters"] = {s: m.filters(s) for s in ("users", "catalog", "songs")}
        return out

    # ------------------------------------------------------------ home, to-do
    @app.get("/api/admin/home")
    async def home(request: Request, user: dict = Depends(admin_user)):
        need("admin_home_cards")
        return {"cards": await asyncio.to_thread(M(request).home)}

    @app.get("/api/admin/todo")
    async def todo(request: Request, user: dict = Depends(admin_user)):
        need("admin_todo_queue")
        return {"items": await asyncio.to_thread(M(request).todo)}

    @app.post("/api/admin/todo/done")
    async def todo_done(body: KRReq, request: Request, user: dict = Depends(admin_user)):
        need("admin_todo_queue", "review_mark_seen")
        try:
            M(request).todo_done(body.kind, body.ref)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.get("/api/admin/review/unseen")
    async def review_unseen(request: Request, user: dict = Depends(admin_user)):
        need("review_mark_seen")
        return M(request).review_unseen(hub_of(request).admin.review())

    # ------------------------------------------------------------ users
    @app.post("/api/admin/users/{uid}/tags")
    async def tags(uid: int, body: TagsReq, request: Request, user: dict = Depends(admin_user)):
        need("admin_user_tags")
        return {"tags": M(request).set_tags(uid, body.tags)}

    @app.get("/api/admin/filters")
    async def filters(request: Request, scope: str = "users", user: dict = Depends(admin_user)):
        need("saved_filters")
        return {"items": M(request).filters(scope)}

    @app.post("/api/admin/filters")
    async def filter_save(body: FilterReq, request: Request, user: dict = Depends(admin_user)):
        need("saved_filters")
        try:
            return {"id": M(request).save_filter(body.scope, body.name, body.params)}
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/filters/{fid}/delete")
    async def filter_del(fid: int, request: Request, user: dict = Depends(admin_user)):
        need("saved_filters")
        M(request).del_filter(fid)
        return {"ok": True}

    @app.post("/api/admin/purge/check")
    async def purge_check(request: Request, user: dict = Depends(admin_user)):
        need("purge_blocked_users")
        m = M(request)
        if m.purge_task and not m.purge_task.done():
            return {"running": True}
        m.purge_task = asyncio.get_running_loop().create_task(m.find_blocked())
        return {"running": True}

    # ------------------------------------------------------------ broadcasts
    @app.post("/api/admin/broadcast/preview")
    async def bc_preview(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("broadcast_preview")
        try:
            await M(request).preview(user["id"], body.text)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/broadcast/{bid}/edit")
    async def bc_edit(bid: int, body: BcEditReq, request: Request, user: dict = Depends(admin_user)):
        need("broadcast_drafts")
        try:
            M(request).edit_draft(bid, body.text, body.target)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/broadcast/{bid}/delete")
    async def bc_del(bid: int, request: Request, user: dict = Depends(admin_user)):
        need("broadcast_drafts", "scheduled_broadcast")
        M(request).del_draft(bid)
        return {"ok": True}

    @app.post("/api/admin/broadcast/{bid}/schedule")
    async def bc_schedule(bid: int, body: AtReq, request: Request, user: dict = Depends(admin_user)):
        try:
            M(request).schedule(bid, body.at)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    # ------------------------------------------------------------ operations
    @app.get("/api/admin/jobs")
    async def jobs(request: Request, user: dict = Depends(admin_user)):
        need("jobs_board")
        return {"items": M(request).jobs()}

    @app.post("/api/admin/jobs/{jid}/cancel")
    async def job_cancel(jid: int, request: Request, user: dict = Depends(admin_user)):
        need("jobs_board")
        return {"ok": M(request).cancel_job(jid)}

    @app.get("/api/admin/scans")
    async def scans(request: Request, user: dict = Depends(admin_user)):
        need("scan_history")
        return {"items": M(request).scans()}

    @app.get("/api/admin/catalog/diffs")
    async def diffs(request: Request, user: dict = Depends(admin_user)):
        need("catalog_diff")
        return {"items": await asyncio.to_thread(M(request).diffs)}

    @app.post("/api/admin/movies/bulk")
    async def bulk(body: BulkReq, request: Request, user: dict = Depends(admin_user)):
        need("bulk_edit")
        try:
            n = await asyncio.to_thread(M(request).bulk, body.ids, body.action, body.value, user["id"])
        except ValueError as e:
            bad(e)
        return {"changed": n}

    @app.post("/api/admin/movies/replace")
    async def replace(body: ReplReq, request: Request, user: dict = Depends(admin_user)):
        need("bulk_find_replace")
        try:
            return await asyncio.to_thread(M(request).find_replace, body.find, body.replace, body.apply, body.regex, user["id"])
        except ValueError as e:
            bad(e)

    @app.get("/api/admin/genres")
    async def genre_list(request: Request, user: dict = Depends(admin_user)):
        from .movies import genres as G
        return {"items": [{"id": g, "name": G.name(g)} for g in G.all_ids()]}            # 2.39.0: every genre

    @app.post("/api/admin/notes")
    async def note_add(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("release_notes_admin")
        try:
            return {"id": M(request).add_note(body.text, body.version)}
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/notes/{nid}/delete")
    async def note_del(nid: int, request: Request, user: dict = Depends(admin_user)):
        need("release_notes_admin")
        M(request).del_note(nid)
        return {"ok": True}

    @app.post("/api/admin/links/scan")
    async def links_scan(request: Request, user: dict = Depends(admin_user)):
        need("link_health_scan")
        m = M(request)
        if m.link_task and not m.link_task.done():
            return m.link_state()
        m.link_task = asyncio.get_running_loop().create_task(m.link_scan())
        return {"running": True, "total": len(m.links()), "done": 0}

    @app.get("/api/admin/links")
    async def links_state(request: Request, user: dict = Depends(admin_user)):
        need("link_health_scan")
        return M(request).link_state()

    @app.get("/api/admin/log.txt")
    async def log_txt(request: Request, user: dict = Depends(admin_user)):
        need("log_download")
        name = time.strftime("hub-log-%Y%m%d-%H%M.txt")
        return Response(content=M(request).log_text().encode("utf-8"), media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/admin/windows")
    async def windows(body: WinReq, request: Request, user: dict = Depends(admin_user)):
        need("time_based_access")
        try:
            if body.remove:
                M(request).del_window(body.feature)
            else:
                M(request).set_window(body.feature, body.days, body.start, body.end)
        except ValueError as e:
            bad(e)
        return {"windows": M(request).windows()}

    @app.post("/api/admin/demo")
    async def demo(body: OnReq, request: Request, user: dict = Depends(admin_user)):
        need("demo_mode")
        M(request).set_demo(user["id"], body.on)
        return {"demo": M(request).demo_on(user["id"])}

    @app.post("/api/admin/new-user-template")
    async def template(body: TplReq, request: Request, user: dict = Depends(admin_user)):
        need("new_user_template")
        return M(request).set_template(body.data)

    @app.post("/api/admin/quick/{action}")
    async def quick(action: str, request: Request, user: dict = Depends(admin_user)):
        need("admin_quick_actions")
        try:
            return {"message": await M(request).quick(action, user["id"], getattr(request.app.state, "bot", None))}
        except ValueError as e:
            bad(e)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"לא הצליח: {e}")

    @app.get("/api/admin/find-id")
    async def find_id(request: Request, q: str = "", user: dict = Depends(admin_user)):
        need("admin_id_search")
        try:
            return M(request).id_search(q[:200])
        except ValueError as e:
            bad(e)

    # ------------------------------------------------------------ statistics (wave 7 D)
    @app.get("/api/admin/insights")
    async def insights(request: Request, user: dict = Depends(admin_user)):
        out = await asyncio.to_thread(M(request).stats)
        if not out and not features.on("monthly_report_export"):
            raise HTTPException(404, "התכונה כבויה כרגע")
        return out

    @app.get("/api/admin/insights/month.csv")
    async def month_csv(request: Request, month: str = "", user: dict = Depends(admin_user)):
        need("monthly_report_export")
        try:
            data, name = await asyncio.to_thread(M(request).monthly_csv, month[:7])
        except ValueError as e:
            bad(e)
        return Response(content=data, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})
