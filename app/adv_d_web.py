"""Wave 9 D over HTTP: /api/admin/advd/* (the panel) and /api/ui/heat, /api/ui/trail (what pages report, anonymous)."""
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


class TextReq(BaseModel):
    text: str


class AssistApplyReq(BaseModel):
    states: dict = {}
    template: str | None = None


class AbReq(BaseModel):
    surface: str
    a: int
    b: int


class AbEndReq(BaseModel):
    winner: str | None = None


class ExpReq(BaseModel):
    name: str = ""
    key: str
    metric: str = "retention"
    min_n: int = 100
    auto: bool = True


class CollabReq(BaseModel):
    slot: str | None = None
    cursor: dict | None = None
    editing: bool = False


class RolloutReq(BaseModel):
    key: str
    auto: bool = True


class PctReq(BaseModel):
    pct: int


class HeatReq(BaseModel):
    page: str
    points: list = []


class TrailReq(BaseModel):
    sid: str
    events: list = []


class StageReq(BaseModel):
    key: str
    state: str


class StageLayReq(BaseModel):
    surface: str
    layout: dict


class ChaosReq(BaseModel):
    n: int = 5


class TokenReq(BaseModel):
    token: str = ""


class PluginReq(BaseModel):
    name: str
    code: str


def register(app, hub_of, current_user, admin_user) -> None:
    D = lambda r: hub_of(r).advd  # noqa: E731

    @app.get("/api/admin/advd")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        from .adv_d import KEYS_D
        d = D(request)
        on = {k: features.on(k) for k in KEYS_D}
        out = {"on": on}
        if on["adv_state_rollout"]:
            out["rollouts"] = d.rollouts()
        if on["adv_ops_staging"] or on["adv_ops_chaos_test"] or on["adv_ops_canary_bot"]:
            out["staging"] = d.staging_diff()
        if on["adv_ops_canary_bot"]:
            out["canary"] = {"token": bool(d.canary_token()), "running": d.canary is not None}
        return out

    # ------------------------------------------------------------ banner
    @app.post("/api/admin/advd/assistant")
    async def assistant(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_ai_assistant")
        try:
            return await D(request).assistant(body.text)
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/assistant/apply")
    async def assistant_apply(body: AssistApplyReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_ai_assistant")
        try:
            return D(request).assistant_apply(body.states, body.template, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/voice")
    async def voice(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_voice")
        return D(request).voice(body.text)

    # ------------------------------------------------------------ layouts
    @app.get("/api/admin/advd/ab-layouts")
    async def ab_layouts(request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_ab")
        return {"items": D(request).ab_layouts()}

    @app.post("/api/admin/advd/ab-layouts")
    async def ab_start(body: AbReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_ab")
        try:
            return {"id": D(request).ab_layout_start(body.surface, body.a, body.b)}
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/ab-layouts/{tid}/end")
    async def ab_end(tid: int, body: AbEndReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_ab")
        try:
            return D(request).ab_layout_end(tid, body.winner, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/rule-check")
    async def rule_check(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_conditional")
        from .adv_expr import ExprError, evaluate
        from .registry import Viewer
        d = D(request)
        ctx = d.ctx(Viewer("mini", user["id"], True, "", frozenset()))
        try:
            return {"ok": True, "now": evaluate(body.text, ctx), "ctx": ctx}
        except ExprError as e:
            return {"ok": False, "error": str(e), "ctx": ctx}

    @app.post("/api/admin/advd/arrange/{surface}")
    async def arrange(surface: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_ai_arrange")
        try:
            return D(request).arrange(surface, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/collab/{surface}")
    async def collab(surface: str, body: CollabReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_live_collab")
        if surface not in LAYOUT_SURFACES:
            raise HTTPException(404, "משטח לא מוכר")
        hub = hub_of(request)
        name = hub.community.display(user["id"]) if hasattr(hub, "community") else str(user["id"])
        return D(request).collab(surface, user["id"], name, body.slot, body.cursor, body.editing)

    # ------------------------------------------------------------ states and experiments
    @app.post("/api/admin/advd/rollouts")
    async def rollout(body: RolloutReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_rollout")
        try:
            return D(request).rollout_start(body.key, user["id"], body.auto)
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/rollouts/{key}")
    async def rollout_set(key: str, body: PctReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_rollout")
        try:
            return D(request).rollout_set(key, body.pct)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advd/experiments")
    async def experiments(request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_ab_tests")
        return {"items": D(request).experiments()}

    @app.post("/api/admin/advd/experiments")
    async def exp_start(body: ExpReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_ab_tests")
        try:
            return {"id": D(request).exp_start(body.name, body.key, body.metric, body.min_n, body.auto)}
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/experiments/{eid}/decide")
    async def exp_decide(eid: int, body: AbEndReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_exp_ab_tests")
        try:
            return D(request).exp_decide(eid, user["id"], body.winner)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advd/heat")
    async def heat(request: Request, page: str = "index.html", days: int = 30, user: dict = Depends(admin_user)):
        need("adv_exp_heatmap_taps")
        return D(request).heatmap(page, max(1, min(days, 90)))

    @app.get("/api/admin/advd/sessions")
    async def sessions(request: Request, sid: str = "", user: dict = Depends(admin_user)):
        need("adv_exp_session_replay_lite")
        d = D(request)
        return {"events": d.session(sid)} if sid else {"items": d.sessions()}

    # ------------------------------------------------------------ staging, chaos, canary
    @app.post("/api/admin/advd/staging")
    async def staging_new(request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_staging", "adv_ops_chaos_test", "adv_ops_canary_bot")
        return D(request).staging_create(user["id"])

    @app.put("/api/admin/advd/staging")
    async def staging_set(body: StageReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_staging")
        try:
            return D(request).staging_set(body.key, body.state)
        except RegistryError as e:
            return err(e)

    @app.put("/api/admin/advd/staging/layout")
    async def staging_layout(body: StageLayReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_staging")
        try:
            return D(request).staging_layout(body.surface, body.layout)
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/staging/promote")
    async def promote(request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_staging")
        try:
            return D(request).promote(user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/staging/preview")
    async def staging_preview(request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_staging")
        d = D(request)
        st = d.staging()
        if not st:
            raise HTTPException(400, "אין סביבת בדיקה")
        return {"token": hub_of(request).advc.preview(st["states"], user["id"])}

    @app.delete("/api/admin/advd/staging")
    async def staging_drop(request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_staging")
        D(request).staging_drop()
        return {"ok": True}

    @app.post("/api/admin/advd/chaos")
    async def chaos(body: ChaosReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_chaos_test")
        try:
            return D(request).chaos(body.n)
        except RegistryError as e:
            return err(e)

    @app.put("/api/admin/advd/canary")
    async def canary(body: TokenReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_ops_canary_bot")
        try:
            D(request).set_canary_token(body.token)
        except RegistryError as e:
            return err(e)
        return {"token": bool(body.token.strip())}

    # ------------------------------------------------------------ developers
    @app.get("/api/admin/advd/plugins")
    async def plugins(request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_plugin_sdk")
        d = D(request)
        return {"items": d.plugins_loaded, "dir": d.plugin_dir()}

    @app.post("/api/admin/advd/plugins")
    async def plugin_add(body: PluginReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_plugin_sdk")
        try:
            r = D(request).add_plugin(body.name, body.code)
            hub = hub_of(request)
            await hub.plugins.activate(hub.plugins.files)
            return r
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/plugins/scan")
    async def plugin_scan(request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_plugin_sdk")
        hub = hub_of(request)
        r = D(request).load_plugins()
        try:
            await hub.plugins.activate(hub.plugins.files)
        except Exception as e:  # noqa: BLE001
            return err(RegistryError(f"הטעינה נכשלה: {e}"))
        return r

    @app.post("/api/admin/advd/plugins/{name}/sign")
    async def plugin_sign(name: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_plugin_sdk")
        hub = hub_of(request)
        try:
            r = D(request).sign_plugin(name)
            await hub.plugins.activate(hub.plugins.files)
            return r
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advd/generate")
    async def generate(body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_generator")
        try:
            return await D(request).generate(body.text)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advd/generated")
    async def generated(request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_generator")
        return {"items": D(request).generated()}

    @app.post("/api/admin/advd/generated/{gid}")
    async def generated_ok(gid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_generator")
        try:
            return D(request).approve_generated(gid, user["id"])
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advd/generated/{gid}")
    async def generated_drop(gid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_dev_generator")
        D(request).drop_generated(gid)
        return {"ok": True}

    # ------------------------------------------------------------ what pages report (anonymous)
    @app.post("/api/ui/heat")
    async def ui_heat(body: HeatReq, request: Request, user: dict = Depends(current_user)):
        if features.on("adv_exp_heatmap_taps"):
            return {"n": D(request).heat(body.page, body.points)}
        return {"n": 0}

    @app.post("/api/ui/trail")
    async def ui_trail(body: TrailReq, request: Request, user: dict = Depends(current_user)):
        if features.on("adv_exp_session_replay_lite"):
            return {"n": D(request).trail(user["id"], body.sid, body.events)}
        return {"n": 0}
