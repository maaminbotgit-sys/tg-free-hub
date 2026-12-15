"""Wave 9 B over HTTP: /api/admin/advm/* (the panel) and /api/ui/* (what the pages report: taps, failures, onboarding)."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import features
from .registry import Viewer
from .registry.layout import LAYOUT_SURFACES
from .registry.store import RegistryError


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def err(e: Exception):
    return JSONResponse({"detail": str(e)}, status_code=400)


class TipReq(BaseModel):
    act: bool = True


class BannerReq(BaseModel):
    layout: dict | None = None


class RuleReq(BaseModel):
    surface: str
    version: int
    title: str = ""
    days: str = ""
    start: str = ""
    end: str = ""
    cron: str = ""
    priority: int = 0


class VariantReq(BaseModel):
    layer: str
    layout: dict | None = None


class CopyReq(BaseModel):
    src: str
    dst: str


class OverrideReq(BaseModel):
    key: str
    subject: str
    state: str | None = None


class TempReq(BaseModel):
    key: str
    state: str = "on"
    hours: float = 48


class DecideReq(BaseModel):
    ok: bool


class HookReq(BaseModel):
    url: str = ""
    chat_id: int = 0
    kinds: str = "state"


class GestureReq(BaseModel):
    surface: str
    item: dict


class EntryReq(BaseModel):
    key: str
    id: str = ""
    error: str = ""
    surface: str = "mini"


class StringReq(BaseModel):
    key: str
    lang: str = "en"
    text: str = ""


class TextReq(BaseModel):
    text: str


class SendReq(BaseModel):
    target: str = "all"


def register(app, hub_of, current_user, admin_user) -> None:
    M = lambda r: hub_of(r).advm  # noqa: E731

    @app.get("/api/admin/advm")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        from .adv_more import DEVICES, G_ACTIONS, G_HE, KEYS_B, ROLES, WIDGETS
        m = M(request)
        on = {k: features.on(k) for k in KEYS_B}
        out = {"on": on, "devices": DEVICES, "roles": ROLES, "widgets": WIDGETS, "gestures": G_HE, "g_actions": G_ACTIONS}
        if on["adv_banner_live_viewers"]:
            out["live"] = m.live_now()
        if on["adv_banner_tips"]:
            out["tips"] = m.tips()
        if on["adv_state_approval"]:
            out["approvals"] = [a for a in m.approvals() if a["status"] == "pending"]
        if on["adv_state_expire"]:
            out["expiring"] = m.expiring()
        if on["adv_adapt_self_heal"]:
            out["broken"] = m.broken_list()
        if on["adv_adapt_whatsnew_gen"]:
            out["whatsnew"] = len(m.whatsnew())
        return out

    # ------------------------------------------------------------ banner
    @app.get("/api/admin/advm/live")
    async def live(request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_live_viewers")
        return M(request).live_now()

    @app.get("/api/admin/advm/tips")
    async def tips(request: Request, force: int = 0, user: dict = Depends(admin_user)):
        need("adv_banner_tips")
        return {"items": M(request).tips(bool(force))}

    @app.post("/api/admin/advm/tips/{tid}")
    async def tip_do(tid: str, body: TipReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_tips")
        try:
            return M(request).tip_done(tid, user["id"], body.act)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advm/widgets")
    async def widgets(request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_widgets")
        return M(request).widgets(user["id"])

    @app.get("/api/admin/advm/my-banner")
    async def my_banner(request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_per_admin")
        return {"layout": M(request).banner_layout(user["id"]), "own": M(request).widgets(user["id"])["own"]}

    @app.put("/api/admin/advm/my-banner")
    async def my_banner_put(body: BannerReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_banner_per_admin")
        try:
            return M(request).save_my_banner(user["id"], body.layout)
        except RegistryError as e:
            return err(e)

    # ------------------------------------------------------------ layouts
    @app.get("/api/admin/advm/layout-rules")
    async def rules(request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_schedule")
        return {"items": M(request).rules()}

    @app.post("/api/admin/advm/layout-rules")
    async def rule_add(body: RuleReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_schedule")
        try:
            return {"id": M(request).add_rule(body.surface, body.version, body.title, body.days, body.start, body.end, body.cron, body.priority)}
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advm/layout-rules/{rid}")
    async def rule_del(rid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_schedule")
        M(request).del_rule(rid)
        return {"ok": True}

    @app.get("/api/admin/advm/variants")
    async def variants(request: Request, surface: str = "", layer: str = "", user: dict = Depends(admin_user)):
        need("adv_layout_per_role", "adv_layout_per_device")
        m = M(request)
        if layer:
            return {"layout": m.variant(surface, layer)}
        return {"items": m.variants(surface or None)}

    @app.put("/api/admin/advm/variants/{surface}")
    async def variant_put(surface: str, body: VariantReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_per_role", "adv_layout_per_device")
        try:
            return M(request).save_variant(surface, body.layer, body.layout, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advm/copy")
    async def copy(body: CopyReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_copy_between")
        try:
            return M(request).copy_layout(body.src, body.dst, user["id"])
        except RegistryError as e:
            return err(e)

    @app.post("/api/admin/advm/gestures/check")
    async def gestures(body: GestureReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_layout_gesture_map")
        from .adv_more import gesture_problems
        if body.surface not in LAYOUT_SURFACES:
            raise HTTPException(404, "משטח לא מוכר")
        e, w = gesture_problems(body.surface, body.item)
        return {"errors": e, "warnings": w}

    # ------------------------------------------------------------ states
    @app.get("/api/admin/advm/overrides")
    async def overrides(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_per_user")
        return {"items": M(request).overrides()}

    @app.put("/api/admin/advm/overrides")
    async def override_put(body: OverrideReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_per_user")
        try:
            M(request).set_override(body.key, body.subject.strip(), body.state, user["id"])
        except RegistryError as e:
            return err(e)
        return {"ok": True}

    @app.get("/api/admin/advm/temp")
    async def temp(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_expire")
        return {"items": M(request).expiring()}

    @app.post("/api/admin/advm/temp")
    async def temp_set(body: TempReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_expire")
        try:
            return M(request).set_temp(body.key, body.state, body.hours, user["id"])
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advm/temp/{key}")
    async def temp_del(key: str, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_expire")
        M(request).cancel_temp(key)
        return {"ok": True}

    @app.get("/api/admin/advm/graph")
    async def graph(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_graph")
        return M(request).graph()

    @app.get("/api/admin/advm/costs")
    async def costs(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_cost_aware")
        return M(request).costs()

    @app.get("/api/admin/advm/approvals")
    async def approvals(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_approval")
        return {"items": M(request).approvals()}

    @app.post("/api/admin/advm/approvals/{aid}")
    async def decide(aid: int, body: DecideReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_approval")
        try:
            return M(request).decide(aid, user["id"], body.ok)
        except RegistryError as e:
            return err(e)

    @app.get("/api/admin/advm/webhooks")
    async def hooks(request: Request, user: dict = Depends(admin_user)):
        need("adv_state_webhooks")
        return {"items": M(request).webhooks()}

    @app.post("/api/admin/advm/webhooks")
    async def hook_add(body: HookReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_webhooks")
        try:
            return M(request).add_webhook(body.url, body.chat_id, body.kinds)
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advm/webhooks/{wid}")
    async def hook_del(wid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_state_webhooks")
        M(request).del_webhook(wid)
        return {"ok": True}

    # ------------------------------------------------------------ adapter
    @app.get("/api/admin/advm/broken")
    async def broken(request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_self_heal")
        return {"items": M(request).broken_list()}

    @app.post("/api/admin/advm/heal")
    async def heal(body: EntryReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_self_heal")
        M(request).heal(body.key, body.id)
        return {"ok": True}

    @app.get("/api/admin/advm/strings")
    async def strings(request: Request, lang: str = "en", user: dict = Depends(admin_user)):
        need("adv_adapt_text_i18n")
        return {"items": M(request).string_table(lang), "langs": ["en", "ar", "ru"]}

    @app.put("/api/admin/advm/strings")
    async def string_put(body: StringReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_text_i18n")
        try:
            M(request).set_string(body.key, body.lang, body.text)
        except RegistryError as e:
            return err(e)
        return {"ok": True}

    @app.get("/api/admin/advm/whatsnew")
    async def whatsnew(request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_whatsnew_gen")
        m = M(request)
        return {"drafts": m.whatsnew("draft"), "sent": m.whatsnew("sent")[:10]}

    @app.post("/api/admin/advm/whatsnew/{wid}/ai")
    async def wn_ai(wid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_whatsnew_gen")
        try:
            return {"text": await M(request).ai_rewrite(wid)}
        except RegistryError as e:
            return err(e)
        except Exception as e:  # noqa: BLE001 - no AI provider: the template stays
            return err(RegistryError("ה-AI לא זמין כרגע: " + str(e)[:100]))

    @app.put("/api/admin/advm/whatsnew/{wid}")
    async def wn_edit(wid: int, body: TextReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_whatsnew_gen")
        M(request).edit_whatsnew(wid, body.text)
        return {"ok": True}

    @app.post("/api/admin/advm/whatsnew/{wid}/send")
    async def wn_send(wid: int, body: SendReq, request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_whatsnew_gen")
        try:
            return M(request).send_whatsnew(wid, user["id"], body.target)
        except RegistryError as e:
            return err(e)

    @app.delete("/api/admin/advm/whatsnew/{wid}")
    async def wn_drop(wid: int, request: Request, user: dict = Depends(admin_user)):
        need("adv_adapt_whatsnew_gen")
        M(request).drop_whatsnew(wid)
        return {"ok": True}

    # ------------------------------------------------------------ what the pages report
    @app.post("/api/ui/tap")
    async def tap(body: EntryReq, request: Request, user: dict = Depends(current_user)):
        if features.on("adv_adapt_usage_rank") or features.on("adv_banner_tips") or features.on("adv_state_cost_aware") \
                or features.on("adv_layout_ab") or features.on("adv_exp_ab_tests"):
            M(request).tap(user["id"], body.key, body.id, body.surface)
        return {"ok": True}

    @app.post("/api/ui/fail")
    async def fail(body: EntryReq, request: Request, user: dict = Depends(current_user)):
        need("adv_adapt_self_heal")
        return {"hidden": M(request).entry_failed(body.key, body.id, body.error)}

    @app.get("/api/ui/onboarding")
    async def onboarding(request: Request, surface: str = "mini", user: dict = Depends(current_user)):
        need("adv_adapt_onboarding_gen")
        v = Viewer.from_headers(surface, user["id"], user["is_admin"], None, None)
        return {"steps": M(request).onboarding(v)}
