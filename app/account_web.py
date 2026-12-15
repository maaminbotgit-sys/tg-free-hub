"""Wave 6 D over HTTP: the account (profiles, prefs, export / import, delete, devices) and the notifications / support."""
from __future__ import annotations

import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import features
from .security import make_token
from .version import APP_VERSION


class NameReq(BaseModel):
    name: str = ""


class ValReq(BaseModel):
    value: str = ""


class ProfileReq(BaseModel):
    name: str | None = None
    avatar: str | None = None
    kids: str | None = None
    pin: str | None = None
    old_pin: str = ""


class PinReq(BaseModel):
    pin: str = ""


class PrefsReq(BaseModel):
    data: dict = {}
    ts: float = 0


class IdsReq(BaseModel):
    ids: list[int] = []


class QuietReq(BaseModel):
    start: int | None = None
    end: int | None = None


class TextReq(BaseModel):
    text: str = ""


class ConfirmReq(BaseModel):
    confirm: str = ""


class CodeReq(BaseModel):
    code: str


class TypesReq(BaseModel):
    off: list[str] = []


class SnoozeReq(BaseModel):
    hours: float = 0


class TicketReq(BaseModel):
    text: str
    kind: str = "support"
    info: dict = {}


class FaqReq(BaseModel):
    q: str
    a: str
    keys: str = ""


class SchedReq(BaseModel):
    text: str
    when: str
    target: str = "all"


class PlanReq(BaseModel):
    user_id: int
    plan: str = ""
    days: int = 0


def need(k: str) -> None:
    if not features.on(k):
        raise HTTPException(404, "התכונה כבויה כרגע")


def bad(e: Exception):
    raise HTTPException(400, str(e))


def register(app, hub_of, current_user, admin_user) -> None:
    A = lambda r: hub_of(r).account  # noqa: E731
    N = lambda r: hub_of(r).notifs  # noqa: E731

    # ------------------------------------------------------------ account
    @app.get("/api/account")
    async def account(request: Request, user: dict = Depends(current_user)):
        out = A(request).me(user["id"])
        if features.on("whoami_card"):
            out["whoami"] = A(request).whoami(user["id"], request.query_params.get("surface", ""), APP_VERSION)
        if features.on("notif_types"):
            out["notif_types"] = N(request).types(user["id"])
        if features.on("snooze_notifs"):
            out["snoozed_until"] = N(request).snoozed_until(user["id"])
        if features.on("unread_badge") or features.on("notif_center"):
            out["unread"] = N(request).unread(user["id"])
        return out

    def setter(path, key, fn):
        @app.post(path, name=path)
        async def _set(body: ValReq, request: Request, user: dict = Depends(current_user)):
            try:
                return {key: fn(A(request), user["id"], body.value)}
            except ValueError as e:
                bad(e)
    setter("/api/account/name", "nickname", lambda a, u, v: a.set_name(u, v))
    setter("/api/account/avatar", "avatar", lambda a, u, v: a.set_avatar(u, v))
    setter("/api/account/gender", "gender", lambda a, u, v: a.set_gender(u, v))
    setter("/api/account/lang", "lang_pref", lambda a, u, v: a.set_lang(u, v))

    @app.post("/api/account/genres")
    async def genres(body: IdsReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"genres": A(request).set_genres(user["id"], body.ids)}
        except ValueError as e:
            bad(e)

    @app.post("/api/account/quiet")
    async def quiet(body: QuietReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"quiet": A(request).set_quiet(user["id"], body.start, body.end)}
        except ValueError as e:
            bad(e)

    @app.get("/api/account/photo")
    async def photo(request: Request, user: dict = Depends(current_user)):
        need("sync_tg_profile")
        hub = hub_of(request)
        fid = await A(request).sync_photo(user["id"])
        if not fid:
            raise HTTPException(404, "אין תמונה")
        data = await hub.tg.download(fid)
        return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    # profiles
    @app.get("/api/account/profiles")
    async def profiles(request: Request, user: dict = Depends(current_user)):
        need("multi_profiles")
        return {"items": A(request).profiles(user["id"])}

    @app.post("/api/account/profiles")
    async def profile_add(body: ProfileReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"id": A(request).add_profile(user["id"], body.name or "", body.avatar or "", body.kids or "")}
        except ValueError as e:
            bad(e)

    @app.post("/api/account/profiles/{pid}")
    async def profile_edit(pid: int, body: ProfileReq, request: Request, user: dict = Depends(current_user)):
        need("multi_profiles")
        try:
            A(request).edit_profile(user["id"], pid, body.name, body.avatar, body.kids, body.pin, body.old_pin)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/account/profiles/{pid}/delete")
    async def profile_del(pid: int, body: PinReq, request: Request, user: dict = Depends(current_user)):
        need("multi_profiles")
        try:
            A(request).delete_profile(user["id"], pid, body.pin)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/account/profiles/{pid}/enter")
    async def profile_enter(pid: int, body: PinReq, request: Request, user: dict = Depends(current_user)):
        need("multi_profiles")
        try:
            return {"header": A(request).enter(user["id"], pid, body.pin)}
        except ValueError as e:
            raise HTTPException(403, str(e))

    # prefs, quota, activity, export / import, delete, devices
    @app.get("/api/account/prefs")
    async def prefs_get(request: Request, user: dict = Depends(current_user)):
        need("prefs_cloud_sync")
        return A(request).prefs_get(user["id"])

    @app.put("/api/account/prefs")
    async def prefs_put(body: PrefsReq, request: Request, user: dict = Depends(current_user)):
        try:
            return A(request).prefs_put(user["id"], body.data, body.ts or time.time())
        except ValueError as e:
            bad(e)

    @app.get("/api/quota")
    async def quota(request: Request, user: dict = Depends(current_user)):
        need("quota_meter")
        return A(request).quota(user["id"])

    @app.get("/api/account/activity")
    async def activity(request: Request, user: dict = Depends(current_user)):
        need("activity_feed")
        return {"items": A(request).activity(user["id"])}

    @app.get("/api/account/export")
    async def export(request: Request, fmt: str = "json", user: dict = Depends(current_user)):
        need("export_my_lists")
        name, data = A(request).export_lists(user["id"], "csv" if fmt == "csv" else "json")
        return Response(content=data, media_type="text/csv; charset=utf-8" if name.endswith(".csv") else "application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/account/import")
    async def import_(body: TextReq, request: Request, user: dict = Depends(current_user)):
        if len(body.text) > 400_000:
            raise HTTPException(400, "הקובץ גדול מדי")
        try:
            return A(request).import_lists(user["id"], body.text)
        except ValueError as e:
            bad(e)

    @app.post("/api/account/delete")
    async def delete(body: ConfirmReq, request: Request, user: dict = Depends(current_user)):
        if body.confirm != "מחק":
            raise HTTPException(400, "כדי למחוק כותבים: מחק")
        try:
            return A(request).delete_account(user["id"])
        except ValueError as e:
            bad(e)

    @app.post("/api/account/link-code")
    async def link_code(request: Request, user: dict = Depends(current_user)):
        try:
            return A(request).link_code(user["id"])
        except ValueError as e:
            bad(e)

    @app.get("/api/auth/code")
    async def code_enabled():
        return {"enabled": features.on("link_devices")}

    @app.post("/api/auth/code")
    async def code_login(body: CodeReq, request: Request):
        need("link_devices")
        hub = hub_of(request)
        from .hub import RateLimited
        client = getattr(request, "client", None)
        try:                                              # guessing codes: 10 tries a minute per address
            hub.rate_limit(-7_000_000_000 - (hash(client.host if client else "") % 1000), 10)
        except RateLimited:
            raise HTTPException(429, "יותר מדי ניסיונות. נסו שוב בעוד דקה.")
        wait = hub.sec.login_allowed(request)                                          # ip_throttle_login (wave 8)
        if wait:
            raise HTTPException(429, f"יותר מדי ניסיונות כניסה שנכשלו. נסו שוב בעוד {int(wait // 60) + 1} דקות.")
        try:
            uid = A(request).redeem(body.code)
        except ValueError as e:
            hub.admin.login_attempt("device_code", (body.code or "")[:3] + "***", False, str(e))     # login_attempts
            hub.sec.login_failed(request)
            raise HTTPException(400, str(e))
        hub.admin.login_attempt("device_code", str(uid), True)
        from .applogin import TOKEN_TTL
        return {"status": "ok", "token": make_token(hub.s.secret_key, uid, TOKEN_TTL), "user_id": uid}

    @app.post("/api/account/logout-all")
    async def logout_all(request: Request, user: dict = Depends(current_user)):
        try:
            A(request).logout_all(user["id"])
        except ValueError as e:
            bad(e)
        return {"ok": True}

    # ------------------------------------------------------------ notifications
    @app.get("/api/notifs")
    async def notifs(request: Request, user: dict = Depends(current_user)):
        need("notif_center")
        return {"items": N(request).items(user["id"]), "unread": N(request).unread(user["id"])}

    @app.get("/api/notifs/unread")
    async def unread(request: Request, user: dict = Depends(current_user)):
        need("unread_badge")
        return {"unread": N(request).unread(user["id"])}

    @app.post("/api/notifs/read")
    async def read(request: Request, id: int = 0, user: dict = Depends(current_user)):
        N(request).mark_read(user["id"], id or None)
        return {"ok": True}

    @app.post("/api/notifs/types")
    async def types(body: TypesReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"off": N(request).set_types(user["id"], body.off)}
        except ValueError as e:
            bad(e)

    @app.post("/api/notifs/snooze")
    async def snooze(body: SnoozeReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"until": N(request).snooze(user["id"], body.hours)}
        except ValueError as e:
            bad(e)

    # ------------------------------------------------------------ support
    @app.get("/api/support")
    async def tickets(request: Request, user: dict = Depends(current_user)):
        out = {}
        if features.on("support_ticket") or features.on("report_problem"):
            out["tickets"] = N(request).tickets(user["id"])
        if features.on("faq_section"):
            out["faq"] = [{"q": f["q"], "a": f["a"]} for f in N(request).faq()]
        if not out:
            raise HTTPException(404, "התכונה כבויה כרגע")
        return out

    @app.post("/api/support")
    async def ticket_new(body: TicketReq, request: Request, user: dict = Depends(current_user)):
        try:
            return await N(request).open_ticket(user["id"], body.text, "bug" if body.kind == "bug" else "support", body.info)
        except ValueError as e:
            bad(e)

    @app.get("/api/support/{tid}")
    async def ticket(tid: int, request: Request, user: dict = Depends(current_user)):
        try:
            return N(request).thread(tid, None if user["is_admin"] else user["id"])
        except ValueError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/support/{tid}/reply")
    async def ticket_reply(tid: int, body: TextReq, request: Request, user: dict = Depends(current_user)):
        try:
            await N(request).reply(tid, body.text, False, user["id"])
        except ValueError as e:
            bad(e)
        return {"ok": True}

    # ------------------------------------------------------------ the admin
    @app.get("/api/admin/support")
    async def admin_support(request: Request, user: dict = Depends(admin_user)):
        n = N(request)
        out = {"tickets": n.tickets(), "faq": n.faq()}
        if features.on("bot_scheduled_msgs"):
            out["scheduled"] = n.scheduled()
        return out

    @app.post("/api/admin/support/{tid}/reply")
    async def admin_reply(tid: int, body: TextReq, request: Request, user: dict = Depends(admin_user)):
        try:
            await N(request).reply(tid, body.text, True)
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/support/{tid}/close")
    async def admin_close(tid: int, request: Request, user: dict = Depends(admin_user)):
        N(request).close(tid)
        return {"ok": True}

    @app.post("/api/admin/faq")
    async def faq_new(body: FaqReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"id": N(request).faq_save(None, body.q, body.a, body.keys)}
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/faq/{fid}")
    async def faq_edit(fid: int, body: FaqReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"id": N(request).faq_save(fid, body.q, body.a, body.keys)}
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/faq/{fid}/delete")
    async def faq_del(fid: int, request: Request, user: dict = Depends(admin_user)):
        N(request).faq_delete(fid)
        return {"ok": True}

    @app.post("/api/admin/schedule")
    async def sched(body: SchedReq, request: Request, user: dict = Depends(admin_user)):
        from .notifs import parse_when
        try:
            return {"id": N(request).schedule(body.text, parse_when(body.when), body.target.strip() or "all", user["id"])}
        except ValueError as e:
            bad(e)

    @app.post("/api/admin/schedule/{sid}/delete")
    async def unsched(sid: int, request: Request, user: dict = Depends(admin_user)):
        N(request).unschedule(sid)
        return {"ok": True}

    @app.post("/api/admin/plan")
    async def plan(body: PlanReq, request: Request, user: dict = Depends(admin_user)):
        need("membership_status")
        return A(request).set_plan(body.user_id, body.plan, body.days)
