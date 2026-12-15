"""Wave 9 C over HTTP: /api/admin/advc/* (the panel), /api/me/* (own layout, codes, votes), /api/public/features,
/api/ext/* (API keys), and FeatureLimitASGI (a request ceiling and a time budget per idea, by path)."""
from __future__ import annotations

import hashlib
import json
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from . import features
from .registry import Viewer
from .registry.layout import LAYOUT_SURFACES
from .registry.store import STATES, RegistryError


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def err(e: Exception):
    return JSONResponse({"detail": str(e)}, status_code=400)


class FeatureLimitASGI:
    """adv_ops_rate_by_feature + adv_ops_perf_budget for HTTP: paths the admin tied to an idea."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        hub = getattr(getattr(scope.get("app"), "state", None), "hub", None)
        c = getattr(hub, "advc", None)
        path = scope.get("path", "")
        key = c.path_feature(path) if c is not None and path.startswith("/api/") else None
        if not key:
            return await self.app(scope, receive, send)
        hd = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        who = hashlib.sha1((hd.get("authorization", "") + hd.get("x-init-data", "")[:200] or str((scope.get("client") or ("", 0))[0])).encode()).hexdigest()[:16]
        if not c.allow(key, who):
            body = json.dumps({"detail": "יותר מדי בקשות לתכונה הזו. נסו שוב בעוד דקה."}, ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 429, "headers": [(b"content-type", b"application/json"), (b"retry-after", b"60")]})
            await send({"type": "http.response.body", "body": body})
            return
        t0 = time.perf_counter()
        try:
            await self.app(scope, receive, send)
        finally:
            c.measure(key, (time.perf_counter() - t0) * 1000)


class ToggleReq(BaseModel):
    key: str
    on: bool = True


class FreeReq(BaseModel):
    surface: str
    slots: list[str] = []


class MyLayoutReq(BaseModel):
    surface: str = "mini"
    slots: dict = {}


class StepReq(BaseModel):
    key: str
    step: str


class VoteReq(BaseModel):
    key: str
    vote: int


class AudienceReq(BaseModel):
    key: str
    audience: str = "all"


class CodeReq(BaseModel):
    key: str
    uses: int = 1
    days_valid: int = 14
    grant_days: int = 30
    note: str = ""


class RedeemReq(BaseModel):
    code: str


class WindowsReq(BaseModel):
    rules: list[dict] = []
    main_admin: int | None = None


class RateReq(BaseModel):
    key: str
    per_min: int
    prefix: str = ""


class BudgetReq(BaseModel):
    key: str
    ms: int | None = None


class KeyReq(BaseModel):
    name: str
    scopes: list[str]
    per_min: int = 60


class PreviewReq(BaseModel):
    states: dict = {}


class ExtStateReq(BaseModel):
    state: str


class ExtSnapReq(BaseModel):
    name: str = ""


def register(app, hub_of, current_user, admin_user) -> None:
    C = lambda r: hub_of(r).advc  # noqa: E731

    @app.get("/api/admin/advc")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        from .adv_c import KEYS_C, SCOPES
        c = C(request)
        on = {k: features.on(k) for k in KEYS_C}
        out = {"on": on, "scopes": SCOPES}
        if on["adv_user_own_toggles"]:
            out["user_toggles"] = sorted(c.user_toggles())
        if on["adv_exp_beta_group"]:
            out["audience"] = c.audience()
        if on["adv_exp_auto_sunset"]:
            out["sunset"] = c.sunset()
        if on["adv_ops_change_windows"]:
            out["windows"] = c.windows()
            out["main_admin"] = c.main_admin()
            out["in_window"] = c.in_window()
        if on["adv_user_own_layout"]:
            out["free_slots"] = c.free_slots()
        return out

    @app.post("/api/admin/advc/user-toggle")
    async def user_toggle(body: ToggleReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_user_own_toggles")
        try:
            return {"key": body.key, "on": C(request).set_user_toggle(body.key, body.on)}
        except RegistryError as e:
            return err(e)

    @app.put("/api/admin/advc/free-slots")
    async def free_slots(body: FreeReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_user_own_layout")
        try:
            return C(request).set_free_slots(body.surface, body.slots)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advc/funnels")
    async def funnels(request: Request, days: int = 14, user: dict = Depends(admin_user)):
        need("adv_exp_funnels")
        return {"items": C(request).funnels(max(1, min(days, 90)))}

    @app.get("/api/admin/advc/feedback")
    async def feedback(request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_feedback_inline")
        c = C(request)
        names = {f["key"]: f["name"] for f in c.reg.all()}
        v = c.votes()
        return {"items": [{"key": k, "name": names.get(k, k), **v.get(k, {"up": 0, "down": 0})} for k in set(v) | set(c.fresh())]}

    @app.post("/api/admin/advc/audience")
    async def audience(body: AudienceReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_beta_group")
        try:
            return {"audience": C(request).set_audience(body.key, body.audience)}
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advc/codes")
    async def codes(request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_early_access_codes")
        return {"items": C(request).codes()}

    @app.post("/api/admin/advc/codes")
    async def code_new(body: CodeReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_early_access_codes")
        try:
            return {"code": C(request).new_code(body.key, body.uses, body.days_valid, body.grant_days, body.note, user["id"])}
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advc/codes/{code}")
    async def code_del(code: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_early_access_codes")
        C(request).del_code(code)
        return {"ok": True}

    @app.post("/api/admin/advc/sunset/{key}")
    async def sunset_do(key: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_auto_sunset")
        try:
            return hub_of(request).core.reg.set_state(key, "cancelled", user["id"], force=True)
        except RegistryError as e:
            return err(e)

    @app.put("/api/admin/advc/windows")
    async def windows(body: WindowsReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_change_windows")
        c = C(request)
        if body.main_admin is not None:
            if user["id"] != c.main_admin():
                raise HTTPException(403, "רק המנהל הראשי יכול להעביר את התפקיד")
            if body.main_admin not in hub_of(request).s.admin_ids:
                raise HTTPException(400, "זה לא מנהל")
            hub_of(request).db.meta_set("adv:main_admin", str(body.main_admin))
        try:
            return {"rules": c.set_windows(body.rules), "main_admin": c.main_admin()}
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advc/rates")
    async def rates(request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_rate_by_feature", "adv_ops_perf_budget")
        c = C(request)
        return {"items": c.rate_rules(), "budgets": c.budgets(), "perf": c.perf()}

    @app.post("/api/admin/advc/rates")
    async def rate_add(body: RateReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_rate_by_feature", "adv_ops_perf_budget")
        try:
            return {"id": C(request).add_rate(body.key, body.per_min, body.prefix)}
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advc/rates/{rid}")
    async def rate_del(rid: int, request: Request, user: dict = Depends(admin_user)):
        C(request).del_rate(rid)
        return {"ok": True}

    @app.post("/api/admin/advc/budgets")
    async def budget(body: BudgetReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_perf_budget")
        try:
            return {"budgets": C(request).set_budget(body.key, body.ms)}
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advc/keys")
    async def keys(request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_api_public")
        return {"items": C(request).api_keys()}

    @app.post("/api/admin/advc/keys")
    async def key_new(body: KeyReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_api_public")
        try:
            return {"key": C(request).new_key(body.name, body.scopes, body.per_min, user["id"])}
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advc/keys/{kid}")
    async def key_del(kid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_api_public")
        C(request).revoke_key(kid)
        return {"ok": True}

    @app.get("/api/admin/advc/git")
    async def git(request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_git_sync")
        c = C(request)
        return {"log": c.git_log(), "dir": c.repo_dir(), "remote": bool(str(features.cfg("adv_dev_git_sync", "remote", "") or ""))}

    @app.post("/api/admin/advc/git")
    async def git_now(request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_git_sync")
        import asyncio
        return await asyncio.to_thread(C(request).git_sync, f"ידני: מנהל {user['id']}")

    @app.post("/api/admin/advc/playground")
    async def playground(body: PreviewReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_playground")
        return {"token": C(request).preview(body.states, user["id"])}

    @app.get("/api/admin/advc/playground/manifest")
    async def playground_manifest(request: Request, token: str = "", surface: str = "mini", user: dict = Depends(admin_user)):
        need("adv_dev_playground")
        v = Viewer.from_headers(surface, user["id"], False, request.headers.get("x-app-version"), request.headers.get("x-app-caps"))
        try:
            return C(request).preview_manifest(token, v)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advc/telemetry")
    async def telemetry(request: Request, days: int = 30, fmt: str = "json", user: dict = Depends(admin_user)):
        need("adv_dev_telemetry_export")
        c = C(request)
        t = c.telemetry(max(1, min(days, 365)))
        if fmt == "csv":
            return Response(c.telemetry_csv(t), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": "attachment; filename=telemetry.csv"})
        return t

    # ------------------------------------------------------------ the user
    @app.get("/api/me/layout")
    async def my_layout(request: Request, surface: str = "mini", user: dict = Depends(current_user)):
        need("adv_user_own_layout")
        try:
            return C(request).my_layout(user["id"], surface if surface in ("app", "mini") else "mini")
        except RegistryError as e:
            return err(e)

    @app.put("/api/me/layout")
    async def my_layout_put(body: MyLayoutReq, request: Request, user: dict = Depends(current_user)):
        need("adv_user_own_layout")
        try:
            return C(request).save_my_layout(user["id"], body.surface if body.surface in ("app", "mini") else "mini", body.slots)
        except RegistryError as e:
            return err(e)

    @app.delete("/api/me/layout")
    async def my_layout_reset(request: Request, surface: str = "mini", user: dict = Depends(current_user)):
        need("adv_user_own_layout")
        C(request).reset_my_layout(user["id"], surface)
        return {"ok": True}

    @app.post("/api/ui/step")
    async def step(body: StepReq, request: Request, user: dict = Depends(current_user)):
        if features.on("adv_exp_funnels"):
            C(request).step(user["id"], body.key, body.step)
        return {"ok": True}

    @app.post("/api/me/vote")
    async def vote(body: VoteReq, request: Request, user: dict = Depends(current_user)):
        need("adv_exp_feedback_inline")
        try:
            return C(request).vote(user["id"], body.key, body.vote)
        except RegistryError as e:
            return err(e)

    @app.post("/api/me/code")
    async def redeem(body: RedeemReq, request: Request, user: dict = Depends(current_user)):
        need("adv_exp_early_access_codes")
        try:
            return C(request).redeem(user["id"], body.code)
        except RegistryError as e:
            return err(e)

    @app.get("/api/public/features")
    async def public_features(request: Request):
        need("adv_ops_status_page_features")
        return C(request).public_features()

    # ------------------------------------------------------------ the API for scripts (adv_dev_api_public)
    def key_of(request: Request, scope: str) -> dict:
        raw = request.headers.get("x-api-key") or (request.headers.get("authorization") or "").replace("Bearer ", "")
        try:
            return C(request).check_key(raw, scope)
        except PermissionError as e:
            raise HTTPException(401 if not raw else 403, str(e))
        except OverflowError as e:
            raise HTTPException(429, str(e))

    @app.get("/api/ext/features")
    async def ext_features(request: Request):
        need("adv_dev_api_public")
        key_of(request, "read")
        reg = hub_of(request).core.reg
        return {"items": [{"key": f["key"], "name": f["name"], "state": f["state"], "effective": reg.is_on(f["key"])} for f in reg.all()]}

    @app.post("/api/ext/features/{key}")
    async def ext_set(key: str, body: ExtStateReq, request: Request):
        need("adv_dev_api_public")
        k = key_of(request, "toggle")
        if body.state not in STATES:
            raise HTTPException(400, "מצב לא מוכר")
        reg = hub_of(request).core.reg
        if not reg.has(key):
            raise HTTPException(404, "רעיון לא מוכר")
        try:
            r = reg.set_state(key, body.state, -int(k["id"]), with_deps=True, force=True)
        except RegistryError as e:
            return err(e)
        return {"key": key, "state": reg.get(key)["state"], "batch": r.get("batch")}

    @app.get("/api/ext/layouts/{surface}")
    async def ext_layout(surface: str, request: Request):
        need("adv_dev_api_public")
        key_of(request, "layout")
        if surface not in LAYOUT_SURFACES:
            raise HTTPException(404, "משטח לא מוכר")
        return hub_of(request).core.layouts.get(surface)

    @app.post("/api/ext/snapshots")
    async def ext_snap(body: ExtSnapReq, request: Request):
        need("adv_dev_api_public")
        k = key_of(request, "snapshot")
        return {"id": hub_of(request).adv.snapshot(body.name or f"API: {k['name']}", "manual", 0)}

    @app.get("/api/ext/telemetry")
    async def ext_tel(request: Request, days: int = 30):
        need("adv_dev_telemetry_export")
        key_of(request, "telemetry")
        return C(request).telemetry(max(1, min(days, 365)))
