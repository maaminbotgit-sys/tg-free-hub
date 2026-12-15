"""HTTP API of the core (2.7.0). Thin: every decision is made in store.py / policy.py / layout.py.

  GET  /api/ui-manifest?surface=bot|app|mini       what a surface shows (ETag, 304 when nothing changed)
  GET  /api/admin/features                          all ideas + counts + banner      POST /api/admin/features/{key}
  POST /api/admin/features/bulk | preset | undo | import       GET /api/admin/features/audit | export | health | banner
  POST /api/admin/registry                          registry_enabled (go back to the old switches)
  GET/PUT /api/admin/layouts/{surface}              POST .../publish  .../reset
  GET/PUT /api/admin/user-control                   GET /api/admin/user-control/preview?uid=&surface=
  GET/PUT /api/me/prefs                             POST /api/me/prefs/reset
"""
from __future__ import annotations

from fastapi import Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from .. import features
from . import (FEATURE_PRESETS, LAYOUT_SURFACES, LEVELS, PRESETS, STATES, SURFACES, RegistryError, Viewer,
               default_layout, validate)
from . import surfaces as sf
from .notify import announce_request, tell_decision
from .store import Conflict, HasDependents, NeedsDeps


class StateReq(BaseModel):
    state: str | None = None            # on | off | cancelled
    reset: bool = False
    cfg: dict | None = None
    level: str | None = None            # locked | hide | arrange
    with_deps: bool = False
    force: bool = False
    surface: str | None = None          # a state for one surface only
    dry_run: bool = False


class BulkReq(BaseModel):
    keys: list[str] = []
    category: str | None = None
    state: str | None = None
    level: str | None = None
    with_deps: bool = False
    force: bool = False
    dry_run: bool = False


class PresetReq(BaseModel):
    preset: str
    dry_run: bool = False


class UndoReq(BaseModel):
    batch: str


class ImportReq(BaseModel):
    data: dict


class RegistryReq(BaseModel):
    enabled: bool


class LayoutReq(BaseModel):
    layout: dict
    note: str = ""
    publish: bool = False


class PublishReq(BaseModel):
    version: int


class PolicyReq(BaseModel):
    master: str | None = None
    per_surface: dict | None = None
    levels: dict | None = None          # {key: level}
    category: str | None = None         # with level: every idea of the category
    level: str | None = None
    preset: str | None = None


class PrefReq(BaseModel):
    key: str
    hidden: bool | None = None
    order: int | None = None
    label: str | None = None
    surface: str = "mini"
    ts: float | None = None             # adv_uc_sync_devices: when the change was made on the device


class SavePresetReq(BaseModel):
    name: str
    note: str = ""


class ApplyPresetReq(BaseModel):
    name: str
    category: str | None = None


class GroupReq(BaseModel):
    tag: str
    mode: str
    priority: int = 0
    title: str = ""


class TagReq(BaseModel):
    user_id: int
    tag: str
    on: bool = True


class DecideReq(BaseModel):
    approve: bool
    level: str = "hide"


class AccessReq(BaseModel):
    key: str
    note: str = ""


class LimitsReq(BaseModel):
    max_hidden: int | None = None
    pinned: list[str] | None = None


class NoticeReq(BaseModel):
    text: str


def err(e: Exception):
    """Registry errors -> HTTP with the details the panel needs (what to switch on, what would stop)."""
    body = {"detail": str(e)}
    if isinstance(e, NeedsDeps):
        body["needs"] = e.needs
    elif isinstance(e, HasDependents):
        body["dependents"] = e.dependents
    elif isinstance(e, Conflict):
        body["conflicts"] = e.other
    return JSONResponse(body, status_code=getattr(e, "status", 400))


def register(app, hub_of, current_user, admin_user) -> None:
    def core(request):
        return hub_of(request).core

    def item_view(request, key: str) -> dict:
        fl = hub_of(request).features
        return next((i for i in fl.view() if i["id"] == key), None) or core(request).item(key)

    # ------------------------------------------------------------ every surface
    @app.get("/api/ui-manifest")
    async def ui_manifest(request: Request, surface: str = "mini", user: dict = Depends(current_user),
                          x_app_version: str | None = Header(default=None), x_app_caps: str | None = Header(default=None),
                          if_none_match: str | None = Header(default=None)):
        c = core(request)
        v = Viewer.from_headers(surface, user["id"], user["is_admin"], x_app_version, x_app_caps)
        v.device = (request.headers.get("x-device") or "")[:8]          # wave 9: phone / tablet / wide
        v.lang = (request.headers.get("x-lang") or "he")[:5]
        am = getattr(hub_of(request), "advm", None)
        if am is not None:
            am.seen(v.surface, user["id"])                              # adv_banner_live_viewers: the poll is the heartbeat
        tag = c.etag(v)
        if if_none_match and if_none_match.strip() == tag:
            return Response(status_code=304, headers={"ETag": tag, "Cache-Control": "no-cache"})
        body = c.ui_manifest(v)
        fl = hub_of(request).features
        body["flags"] = fl.public()
        body["is_admin"] = user["is_admin"]
        return JSONResponse(body, headers={"ETag": tag, "Cache-Control": "no-cache"})

    # ------------------------------------------------------------ admin: ideas
    @app.get("/api/admin/features")
    async def admin_features(request: Request, user: dict = Depends(admin_user)):
        hub = hub_of(request)
        c = hub.core
        cats = [{"id": k, "title": v[0]} for k, v in features.CATS.items()]
        return {"cats": cats, "items": hub.features.view(), "counts": c.reg.counts(), "levels": c.reg.level_counts(),
                "banner": c.banner(), "registry_enabled": c.reg.enabled, "rev": c.reg.rev(),
                "presets": FEATURE_PRESETS, "policy_presets": PRESETS}

    @app.post("/api/admin/features/bulk")
    async def admin_features_bulk(body: BulkReq, request: Request, user: dict = Depends(admin_user)):
        c = core(request)
        keys = [k for k in body.keys if c.reg.has(k)]
        if body.category:
            keys += [f["key"] for f in c.reg.all() if f["category"] == body.category or
                     features.CATALOG.get(f["key"]) and features.CATALOG[f["key"]].cat == body.category]
        keys = list(dict.fromkeys(keys))
        if not keys:
            raise HTTPException(400, "לא נבחרו רעיונות")
        try:
            if body.state:
                return c.reg.set_many(keys, body.state, user["id"], body.with_deps, body.force, dry_run=body.dry_run)
            if body.level:
                if body.dry_run:
                    return {"dry_run": True, "changes": [(k, c.reg.get(k)["user_control"], body.level) for k in keys
                                                         if c.reg.get(k)["user_control"] != body.level]}
                return c.reg.set_level(keys, body.level, user["id"])
        except RegistryError as e:
            return err(e)
        raise HTTPException(400, "חסר מצב או רמה")

    @app.post("/api/admin/features/preset")
    async def admin_features_preset(body: PresetReq, request: Request, user: dict = Depends(admin_user)):
        from .. import features as _f
        if not _f.on("feature_presets"):
            raise HTTPException(404, "התכונה כבויה כרגע")
        try:
            return core(request).apply_feature_preset(body.preset, user["id"], body.dry_run)
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/features/undo")
    async def admin_features_undo(body: UndoReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).reg.undo(body.batch, user["id"])
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/features/audit")
    async def admin_features_audit(request: Request, limit: int = 100, key: str = "", user: dict = Depends(admin_user)):
        return {"items": core(request).reg.audit(max(1, min(limit, 500)), key or None)}

    @app.get("/api/admin/features/export")
    async def admin_features_export(request: Request, user: dict = Depends(admin_user)):
        return core(request).reg.export()

    @app.post("/api/admin/features/import")
    async def admin_features_import(body: ImportReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).reg.import_(body.data, user["id"])
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/features/health")
    async def admin_features_health(request: Request, user: dict = Depends(admin_user)):
        return core(request).reg.health()

    @app.get("/api/admin/features/banner")
    async def admin_features_banner(request: Request, user: dict = Depends(admin_user)):
        return core(request).banner()

    @app.post("/api/admin/features/{key}")
    async def admin_feature_set(key: str, body: StateReq, request: Request, user: dict = Depends(admin_user)):
        hub = hub_of(request)
        c = hub.core
        if key not in features.CATALOG or not c.reg.has(key):
            raise HTTPException(404, "רעיון לא מוכר")
        out = {}
        try:
            if body.dry_run and body.state:
                return c.reg.set_many([key], body.state, user["id"], body.with_deps, body.force, body.surface,
                                      dry_run=True)
            if body.reset:
                hub.features.reset(key, user["id"])
            if body.state:
                if body.state not in STATES:
                    raise HTTPException(400, "מצב לא מוכר")
                out = c.reg.set_state(key, body.state, user["id"], body.with_deps, body.force, body.surface)
            if body.level:
                out = c.reg.set_level([key], body.level, user["id"])
            if body.cfg:
                hub.features.set_cfg(key, **body.cfg)
        except RegistryError as e:
            return err(e)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {**item_view(request, key), "batch": out.get("batch"), "undo_until": out.get("undo_until"),
                "dependents_stopped": out.get("dependents_stopped", [])}

    @app.post("/api/admin/registry")
    async def admin_registry(body: RegistryReq, request: Request, user: dict = Depends(admin_user)):
        c = core(request)
        c.reg.set_enabled(body.enabled, user["id"])
        hub_of(request).features._cache.clear()
        return {"registry_enabled": c.reg.enabled}

    # ------------------------------------------------------------ admin: layouts
    @app.get("/api/admin/layouts/{surface}")
    async def admin_layout_get(surface: str, request: Request, user: dict = Depends(admin_user)):
        c = core(request)
        if surface not in LAYOUT_SURFACES:
            raise HTTPException(404, "משטח לא מוכר")
        base = LAYOUT_SURFACES[surface]
        tray = [{**e.as_dict(k), "name": (c.reg.get(k)["name"] if c.reg.has(k) else k),
                 "active": spec.core or c.reg.is_on(k, base)}
                for k, spec in sf.specs().items() for e in spec.entries.get(base, [])]
        return {"surface": surface, "live": c.layouts.get(surface), "draft": c.layouts.get(surface, draft=True),
                "versions": c.layouts.versions(surface), "default": default_layout(surface), "tray": tray}

    @app.put("/api/admin/layouts/{surface}")
    async def admin_layout_put(surface: str, body: LayoutReq, request: Request, user: dict = Depends(admin_user)):
        c = core(request)
        if surface not in LAYOUT_SURFACES:
            raise HTTPException(404, "משטח לא מוכר")
        errs = validate(surface, body.layout)
        if errs:
            return JSONResponse({"detail": "הפריסה לא תקינה", "errors": errs}, status_code=400)
        try:
            v = c.layouts.save(surface, body.layout, user["id"], body.note)
            if body.publish:
                v = c.layouts.publish(surface, v["version"], user["id"])
        except RegistryError as e:
            return err(e)
        return v

    @app.post("/api/admin/layouts/{surface}/publish")
    async def admin_layout_publish(surface: str, body: PublishReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).layouts.publish(surface, body.version, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/layouts/{surface}/reset")
    async def admin_layout_reset(surface: str, request: Request, user: dict = Depends(admin_user)):
        if surface not in LAYOUT_SURFACES:
            raise HTTPException(404, "משטח לא מוכר")
        return core(request).layouts.reset(surface, user["id"])

    # ------------------------------------------------------------ admin: user control (second layer)
    @app.get("/api/admin/user-control")
    async def admin_uc_get(request: Request, user: dict = Depends(admin_user)):
        c = core(request)
        items = [{"key": f["key"], "name": f["name"], "category": f["category"], "level": f["user_control"],
                  "suggested": f["uc_default"], "state": f["state"]} for f in c.reg.all()]
        return {"policy": c.policy.get(), "levels": c.reg.level_counts(), "items": items, "presets": PRESETS,
                "suggestions": c.policy.suggestions(5)}

    @app.put("/api/admin/user-control")
    async def admin_uc_put(body: PolicyReq, request: Request, user: dict = Depends(admin_user)):
        c = core(request)
        out: dict = {}
        try:
            if body.master is not None or body.per_surface:
                out["policy"] = c.policy.set(user["id"], body.master, body.per_surface)
            if body.preset:
                out.update(c.ucx.apply(body.preset, user["id"], body.category))
            elif body.category and body.level:
                keys = [f["key"] for f in c.reg.all() if f["category"] == body.category]
                out.update(c.reg.set_level(keys, body.level, user["id"]))
            if body.levels:
                batch = out.get("batch")
                groups: dict[str, list[str]] = {}
                for k, lv in body.levels.items():
                    if lv not in LEVELS or not c.reg.has(k):
                        raise HTTPException(400, f"ערך לא תקין: {k}")
                    groups.setdefault(lv, []).append(k)
                for lv, keys in groups.items():
                    r = c.reg.set_level(keys, lv, user["id"], batch=batch)
                    batch = r["batch"]
                out["batch"] = batch
        except RegistryError as e:
            return err(e)
        out.setdefault("policy", c.policy.get())
        out["levels_count"] = c.reg.level_counts()
        return out

    @app.get("/api/admin/user-control/preview")
    async def admin_uc_preview(request: Request, uid: int = 0, surface: str = "mini", tag: str = "",
                               user: dict = Depends(admin_user)):
        """"כך המשתמש רואה": the manifest and the "ההתאמה שלי" screen of a plain user (not an admin), read only.
        Without uid: a dummy user (adv_uc_preview_as_user), optionally with a group tag."""
        c = core(request)
        if surface not in SURFACES:
            raise HTTPException(400, "משטח לא מוכר")
        if c.reg.is_on("adv_uc_preview_as_user"):
            try:
                return c.ucx.preview(uid, surface, tag)
            except RegistryError as e:
                return err(e)
        v = Viewer(surface, uid or None, False)
        m = c.ui_manifest(v)
        return {"manifest": m, "personal": c.policy.items_for(uid, surface) if uid else [],
                "open": c.policy.open_for(surface), "read_only": True}

    # ------------------------------------------------------------ wave 2: user-control extensions
    @app.get("/api/admin/uc")
    async def admin_ucx(request: Request, user: dict = Depends(admin_user)):
        c = core(request)
        x = c.ucx
        on = {k: c.reg.is_on(k) for k in ("adv_uc_presets", "adv_uc_per_group", "adv_uc_request_access",
                                         "adv_uc_user_reset", "adv_uc_sync_devices", "adv_uc_limits",
                                         "adv_uc_preview_as_user", "adv_uc_usage_report", "adv_uc_forced_notices")}
        return {"on": on, "presets": x.presets(), "groups": x.groups() if on["adv_uc_per_group"] else [],
                "requests": x.requests() if on["adv_uc_request_access"] else [], "limits": x.limits(),
                "report": x.report() if on["adv_uc_usage_report"] else None,
                "notices": x.notices(True) if on["adv_uc_forced_notices"] else []}

    @app.post("/api/admin/uc/presets")
    async def admin_ucx_save_preset(body: SavePresetReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).ucx.save_preset(body.name, user["id"], body.note)
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/uc/presets/apply")
    async def admin_ucx_apply_preset(body: ApplyPresetReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).ucx.apply(body.name, user["id"], body.category)
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/uc/presets/{name}")
    async def admin_ucx_del_preset(name: str, request: Request, user: dict = Depends(admin_user)):
        try:
            core(request).ucx.delete_preset(name)
        except RegistryError as e:
            return err(e)
        return {"ok": True}

    @app.put("/api/admin/uc/groups")
    async def admin_ucx_group(body: GroupReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).ucx.set_group(body.tag, body.mode, body.priority, body.title, user["id"])
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/uc/groups/{tag}")
    async def admin_ucx_group_del(tag: str, request: Request, user: dict = Depends(admin_user)):
        try:
            core(request).ucx.delete_group(tag, user["id"])
        except RegistryError as e:
            return err(e)
        return {"ok": True}

    @app.put("/api/admin/uc/tags")
    async def admin_ucx_tag(body: TagReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"user_id": body.user_id, "tags": core(request).ucx.tag_user(body.user_id, body.tag, body.on)}
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/uc/requests/{rid}")
    async def admin_ucx_decide(rid: int, body: DecideReq, request: Request, user: dict = Depends(admin_user)):
        hub = hub_of(request)
        try:
            r = hub.core.ucx.decide(rid, body.approve, user["id"], body.level)
        except RegistryError as e:
            return err(e)
        if not r.get("already"):
            await tell_decision(hub, r)
        return r

    @app.put("/api/admin/uc/limits")
    async def admin_ucx_limits(body: LimitsReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).ucx.set_limits(body.max_hidden, body.pinned, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/notices")
    async def admin_notice_add(body: NoticeReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return core(request).ucx.add_notice(body.text, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/notices/{nid}/end")
    async def admin_notice_end(nid: int, request: Request, user: dict = Depends(admin_user)):
        core(request).ucx.end_notice(nid)
        return {"ok": True}

    @app.get("/api/me/access-requests")
    async def me_access(request: Request, surface: str = "mini", user: dict = Depends(current_user)):
        c = core(request)
        return {"requestable": c.ucx.requestable(user["id"], surface if surface in SURFACES else "mini"),
                "mine": c.ucx.my_requests(user["id"]) if c.reg.is_on("adv_uc_request_access") else []}

    @app.post("/api/me/access-requests")
    async def me_access_add(body: AccessReq, request: Request, user: dict = Depends(current_user)):
        hub = hub_of(request)
        try:
            r = hub.core.ucx.request(user["id"], body.key, body.note)
        except RegistryError as e:
            return err(e)
        if not r.get("duplicate"):
            await announce_request(hub, r["id"])
        return r

    @app.post("/api/me/prefs/restore")
    async def me_prefs_restore(request: Request, user: dict = Depends(current_user)):
        try:
            return core(request).ucx.undo_reset(user["id"])
        except RegistryError as e:
            return err(e)

    @app.get("/api/me/notices")
    async def me_notices(request: Request, user: dict = Depends(current_user)):
        return {"items": core(request).ucx.pending_notices(user["id"])}

    @app.post("/api/me/notices/{nid}/ack")
    async def me_notice_ack(nid: int, request: Request, user: dict = Depends(current_user)):
        core(request).ucx.ack(user["id"], nid)
        return {"ok": True}

    # ------------------------------------------------------------ the user's own preferences
    @app.get("/api/me/prefs")
    async def me_prefs(request: Request, surface: str = "mini", user: dict = Depends(current_user)):
        c = core(request)
        if surface not in SURFACES:
            surface = "mini"
        is_open = c.policy.open_for(surface)
        return {"open": is_open, "surface": surface, "items": c.policy.items_for(user["id"], surface) if is_open else []}

    @app.put("/api/me/prefs")
    async def me_prefs_put(body: PrefReq, request: Request, user: dict = Depends(current_user)):
        c = core(request)
        try:
            return c.policy.set_pref(user["id"], body.key, body.hidden, body.order, body.label,
                                     body.surface if body.surface in SURFACES else "mini", body.ts)
        except RegistryError as e:
            return err(e)

    @app.post("/api/me/prefs/reset")
    async def me_prefs_reset(request: Request, user: dict = Depends(current_user)):
        return core(request).ucx.reset_with_undo(user["id"])
