"""Wave 9 over HTTP: /api/admin/adv/* (each part answers 404 while its switch is off)."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import features
from .registry.layout import LAYOUT_SURFACES
from .registry.store import RegistryError


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def err(e: Exception):
    return JSONResponse({"detail": str(e)}, status_code=400)


class ApplyReq(BaseModel):
    states: dict = {}
    layouts: dict = {}
    with_deps: bool = False
    force: bool = False
    dry_run: bool = False


class SceneReq(BaseModel):
    title: str
    icon: str = "🎬"
    cats: list[str] = []
    keys: list[str] = []
    with_layouts: bool = False


class DryReq(BaseModel):
    dry_run: bool = False


class VersionReq(BaseModel):
    version: int


class TemplateReq(BaseModel):
    name: str


class ScheduleReq(BaseModel):
    key: str
    days: str = ""
    start: str = ""
    end: str = ""
    until: str = ""
    cron: str = ""


class SurfacesReq(BaseModel):
    key: str
    state: str | None = None


class KillReq(BaseModel):
    confirm: str = ""


class CriticalReq(BaseModel):
    key: str
    on: bool = True


class WhatIfReq(BaseModel):
    keys: list[str]
    state: str = "off"


class SnapReq(BaseModel):
    name: str = ""


def register(app, hub_of, current_user, admin_user) -> None:
    A = lambda r: hub_of(r).adv  # noqa: E731

    @app.get("/api/admin/adv")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        from .adv import KEYS_A
        a = A(request)
        on = {k: features.on(k) for k in KEYS_A}
        out = {"on": on, "killed": a.killed() if on["adv_state_kill_switch"] else None,
               "scene": a.active_scene() if on["adv_banner_scenes"] else None}
        if on["adv_state_kill_switch"]:
            out["critical"] = sorted(a.critical())
        if on["adv_banner_scenes"]:
            out["scenes"] = a.scenes()
        if on["adv_layout_templates"]:
            out["templates"] = a.templates()
        if on["adv_dev_schema_validate"]:
            out["manifest_problems"] = a.manifest_problems()[:10]
        return out

    # ------------------------------------------------------------ banner
    @app.get("/api/admin/adv/health")
    async def health(request: Request, force: int = 0, user: dict = Depends(admin_user)):
        need("adv_banner_health_lights")
        return await A(request).health(bool(force))

    @app.get("/api/admin/adv/palette")
    async def palette(request: Request, q: str = "", user: dict = Depends(admin_user)):
        need("adv_banner_command_palette")
        return A(request).palette(q)

    @app.post("/api/admin/adv/apply")
    async def apply(body: ApplyReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_pending_changes")
        try:
            return A(request).apply(body.states, body.layouts, user["id"], body.with_deps, body.force, body.dry_run)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/adv/scenes")
    async def scenes(request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_scenes")
        a = A(request)
        return {"scenes": a.scenes(), "active": a.active_scene(), "cats": [{"id": k, "title": v[0]} for k, v in features.CATS.items()]}

    @app.post("/api/admin/adv/scenes")
    async def scene_save(body: SceneReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_scenes")
        try:
            return {"name": A(request).save_scene(body.title, user["id"], body.cats, body.keys, body.with_layouts, body.icon)}
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/scenes/leave")
    async def scene_leave(request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_scenes")
        try:
            return A(request).leave_scene(user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/scenes/{name}/activate")
    async def scene_on(name: str, body: DryReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_scenes")
        try:
            return A(request).activate_scene(name, user["id"], body.dry_run)
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/adv/scenes/{name}")
    async def scene_del(name: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_scenes")
        A(request).delete_scene(name)
        return {"ok": True}

    # ------------------------------------------------------------ layouts
    def surf(s: str) -> None:
        if s not in LAYOUT_SURFACES:
            raise HTTPException(404, "משטח לא מוכר")

    @app.get("/api/admin/adv/layouts/{surface}/history")
    async def history(surface: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_time_travel")
        surf(surface)
        return {"versions": A(request).layout_history(surface), "live": hub_of(request).core.layouts.get(surface)["version"]}

    @app.get("/api/admin/adv/layouts/{surface}/diff")
    async def diff(surface: str, request: Request, a: int = 0, b: int = 0, user: dict = Depends(admin_user)):
        need("adv_layout_time_travel", "adv_ops_audit_diff")
        surf(surface)
        try:
            return A(request).layout_compare(surface, a, b)
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/layouts/{surface}/restore")
    async def lay_restore(surface: str, body: VersionReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_time_travel")
        surf(surface)
        try:
            return A(request).layout_restore(surface, body.version, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/layouts/{surface}/template")
    async def template(surface: str, body: TemplateReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_templates")
        surf(surface)
        try:
            return A(request).apply_template(surface, body.name, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/normalize")
    async def normalize(request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_migrate_layout")
        return {"fixed": A(request).normalize_all(user["id"])}

    # ------------------------------------------------------------ states
    @app.get("/api/admin/adv/schedules")
    async def schedules(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_schedule")
        return {"items": A(request).schedules()}

    @app.put("/api/admin/adv/schedules")
    async def schedule_put(body: ScheduleReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_schedule")
        try:
            return A(request).set_schedule(body.key, body.days, body.start, body.end, body.until, body.cron, user["id"])
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/adv/schedules/{key}")
    async def schedule_del(key: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_schedule")
        A(request).del_schedule(key)
        return {"ok": True}

    @app.post("/api/admin/adv/surfaces")
    async def surfaces_all(body: SurfacesReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_per_surface")
        try:
            return A(request).surfaces_all(body.key, body.state, user["id"])
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/adv/kill")
    async def kill_plan(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_kill_switch")
        a = A(request)
        return {**a.kill(dry_run=True), "killed": a.killed()}

    @app.post("/api/admin/adv/kill")
    async def kill(body: KillReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_kill_switch")
        if body.confirm != "KILL":
            raise HTTPException(400, "צריך לחיצה כפולה לאישור")
        try:
            return A(request).kill(user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/unkill")
    async def unkill(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_kill_switch")
        try:
            return A(request).unkill(user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/critical")
    async def critical(body: CriticalReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_kill_switch")
        try:
            return {"key": body.key, "critical": A(request).set_critical(body.key, body.on)}
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/dry-run")
    async def what_if(body: WhatIfReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_dry_run")
        try:
            return A(request).dry_run(body.keys, body.state)
        except RegistryError as e:
            return err(e)

    # ------------------------------------------------------------ snapshots, rollback, audit
    @app.get("/api/admin/adv/snapshots")
    async def snaps(request: Request, kind: str = "", user: dict = Depends(admin_user)):
        need("adv_state_snapshots", "adv_ops_one_click_rollback", "adv_state_kill_switch")
        return {"items": A(request).snapshots(kind or None)}

    @app.post("/api/admin/adv/snapshots")
    async def snap_new(body: SnapReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_snapshots")
        return {"id": A(request).snapshot(body.name.strip() or "צילום מצב", "manual", user["id"])}

    @app.get("/api/admin/adv/snapshots/{sid}/diff")
    async def snap_diff(sid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_snapshots", "adv_ops_one_click_rollback")
        try:
            return A(request).snap_diff(sid)
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/adv/snapshots/{sid}/restore")
    async def snap_restore(sid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_snapshots", "adv_ops_one_click_rollback")
        try:
            return A(request).restore(sid, user["id"], "rollback")
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/adv/snapshots/{sid}")
    async def snap_del(sid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_snapshots")
        A(request).delete_snapshot(sid)
        return {"ok": True}

    @app.get("/api/admin/adv/timeline")
    async def timeline(request: Request, days: int = 7, user: dict = Depends(admin_user)):
        need("adv_ops_one_click_rollback")
        return {"items": A(request).timeline(max(1, min(days, 30)))}

    @app.get("/api/admin/adv/audit")
    async def audit(request: Request, limit: int = 40, user: dict = Depends(admin_user)):
        need("adv_ops_audit_diff")
        return {"items": A(request).audit(max(1, min(limit, 150)))}

    @app.get("/api/admin/adv/schema")
    async def schema(request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_schema_validate")
        from .adv_schema import SCHEMAS
        return {"manifest_problems": A(request).manifest_problems(), "schemas": SCHEMAS}
