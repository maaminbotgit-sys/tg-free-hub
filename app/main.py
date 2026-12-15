import asyncio
import base64
import hmac
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import applogin, conversations, features, insights
from .credits import credits_json
from . import files as filelib
from .ai.presets import PRESETS
from .ai.router import AIRouter, AllProvidersFailed, ProviderError
from .bot import Bot
from .config import Settings, load_settings
from .db import DB
from .hub import Hub, RateLimited
from .jobs import JobError, Jobs
from .movies import MovieError
from .upkeep import apk_loop as _apk_loop, catalog_loop as _catalog_loop, startup_models as _startup_models
from .version import APP_VERSION
from .security import make_token, new_code, read_token, validate_init_data
from .media.common import MediaError
from .phone.agent import PhoneError
from .polling import poll_loop, setup_commands as _setup_commands
from .telegram import TG, TGError
from .tguser import store as tgstore

log = logging.getLogger("hub")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


# ---------------------------------------------------------------- request models
class SendReq(BaseModel):
    id: int


class ChatReq(BaseModel):
    message: str


class ProviderReq(BaseModel):
    preset: str | None = None
    name: str | None = None
    type: str | None = None
    base_url: str | None = None
    model: str | None = None
    priority: int | None = None
    key: str | None = None
    label: str = ""


class RoutingReq(BaseModel):
    mode: str


class ProviderPatch(BaseModel):
    tier: str | None = None
    price_in: float | None = None
    price_out: float | None = None
    daily_limit: int | None = None
    name: str | None = None
    base_url: str | None = None
    model: str | None = None
    priority: int | None = None
    enabled: bool | None = None


class KeyReq(BaseModel):
    key: str
    label: str = ""


class KeyPatch(BaseModel):
    enabled: bool | None = None
    label: str | None = None
    reset: bool = False


class DownloadReq(BaseModel):
    url: str
    audio: bool = False


class ClipReq(BaseModel):
    url: str
    start: str
    end: str


class VideoReq(BaseModel):
    topic: str
    lang: str = "he"
    scenes: int = 6
    style: str = ""


class PhoneStart(BaseModel):
    goal: str
    mode: str | None = None


class PhoneStep(BaseModel):
    step: int
    note: str = ""


class PhoneText(BaseModel):
    text: str


class PhoneManual(BaseModel):
    on: bool


class PhoneManualAct(BaseModel):
    kind: str
    x: float = 0
    y: float = 0
    x2: float = 0
    y2: float = 0
    key: str = ""
    text: str = ""


class ModelPick(BaseModel):
    provider_id: int | None = None
    model: str = ""


class MovieSend(BaseModel):
    source_id: int


class CatalogReq(BaseModel):
    full: bool = False
    scan: bool = True


class TmdbReq(BaseModel):
    key: str


class FeatureReq(BaseModel):
    state: str | None = None        # on | off | cancelled
    reset: bool = False
    cfg: dict | None = None


class OtpReq(BaseModel):
    user_id: int


class OtpVerify(BaseModel):
    user_id: int
    code: str


# ---------------------------------------------------------------- app factory
def create_app(settings: Settings | None = None, client: httpx.AsyncClient | None = None) -> FastAPI:
    s = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        http = client or httpx.AsyncClient()
        db = DB(s.db_path)
        tg = TG(s.bot_token, http)
        router = AIRouter(db, s.secret_key, http, s.ai_timeout)
        hub = Hub(s, db, tg, router)
        hub.jobs = Jobs(hub)
        app.state.hub = hub
        app.state.bot = Bot(hub)
        await hub.selfdev.boot()
        app.state.http = http
        app.state.tasks = set()

        if s.ai_keys_seed and not db.meta_get("seeded"):
            n = router.seed(s.ai_keys_seed)
            db.meta_set("seeded", "1")
            log.info("seeded %d AI keys", n)

        from . import tmpclean
        bg = [asyncio.create_task(_startup_models(hub)), asyncio.create_task(_catalog_loop(hub)),
              asyncio.create_task(_apk_loop(hub)), asyncio.create_task(tmpclean.loop(hub))]
        if s.bot_token:
            bg.append(asyncio.create_task(hub.updater.report_on_start()))
            bg.append(asyncio.create_task(hub.selfsync.loop()))
        if s.admin_ids:
            bg.append(asyncio.create_task(hub.tguser.resume_live()))
            bg.append(asyncio.create_task(app.state.bot.remote.announce_restart()))
            bg.append(asyncio.create_task(hub.cards.orphans()))     # cards that were live before the restart
            bg.append(asyncio.create_task(hub.tguser.autosync(sorted(s.admin_ids)[0])))
        if s.bot_token and s.public_url:
            bg.append(asyncio.create_task(_setup_telegram(s, tg)))
        elif s.bot_token:  # no public URL: long polling (Termux / home PC)
            bg.append(asyncio.create_task(_setup_commands(tg, s.admin_ids, s.apk_access == "users")))
            bg.append(asyncio.create_task(poll_loop(app.state.bot, tg)))
        if s.bot_token and s.admin_ids:
            bg.append(asyncio.create_task(_backup_loop(app)))
        yield
        for t in bg:
            t.cancel()
        if client is None:
            await http.aclose()

    app = FastAPI(title="TG Free Hub", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_methods=["*"],
                       allow_headers=["*"], allow_credentials=False)
    hub_of = lambda request: request.app.state.hub  # noqa: E731

    # ------------------------------------------------------------ auth
    def uid_from(init_data: str | None, bearer: str | None) -> int | None:
        if init_data:
            u = validate_init_data(init_data, s.bot_token)
            return u.get("id") if u else None
        if bearer:
            return read_token(s.secret_key, bearer.strip())
        return None

    async def current_user(request: Request,
                           x_init_data: str | None = Header(default=None),
                           authorization: str | None = Header(default=None)) -> dict:
        hub: Hub = hub_of(request)
        uid = None
        if x_init_data:
            u = validate_init_data(x_init_data, s.bot_token)
            uid = u.get("id") if u else None
        elif authorization and authorization.lower().startswith("bearer "):
            uid = read_token(s.secret_key, authorization[7:].strip())
        if not uid:
            raise HTTPException(401, "לא מחובר")
        if not hub.is_allowed(uid):
            raise HTTPException(403, "אין לך הרשאה")
        if features.on("maintenance_mode") and not hub.is_admin(uid):
            raise HTTPException(503, str(features.cfg("maintenance_mode", "text")))
        return {"id": uid, "is_admin": hub.is_admin(uid)}

    async def admin_user(user: dict = Depends(current_user)) -> dict:
        if not user["is_admin"]:
            raise HTTPException(403, "למנהלים בלבד")
        return user

    from .apk.web import register as _register_apk
    _register_apk(app, hub_of, current_user)          # /api/apk/* for web/apk.html
    from .music.web import register as _register_music
    _register_music(app, hub_of, current_user)        # /api/music/* for web/music.html, /api/prefs/download

    # ------------------------------------------------------------ public
    @app.get("/health")
    async def health():
        return {"ok": True, "t": int(time.time()), "version": APP_VERSION}

    @app.post(s.webhook_path)
    async def webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
        if x_telegram_bot_api_secret_token != s.webhook_secret:
            raise HTTPException(403)
        update = await request.json()
        task = asyncio.create_task(request.app.state.bot.handle(update))
        request.app.state.tasks.add(task)
        task.add_done_callback(request.app.state.tasks.discard)
        return {"ok": True}

    @app.post("/api/auth/request")
    async def auth_request(body: OtpReq, request: Request):
        hub: Hub = hub_of(request)
        uid = body.user_id
        generic = {"ok": True}
        if not hub.is_allowed(uid):
            return generic  # do not reveal who is allowed
        row = hub.db.one("SELECT * FROM otp WHERE user_id=?", (uid,))
        if row and row["expires"] - 600 + 30 > time.time():
            raise HTTPException(429, "המתן 30 שניות לפני בקשה חדשה")
        code = new_code()
        hub.db.x("INSERT INTO otp(user_id,code,expires,tries) VALUES(?,?,?,0) "
                 "ON CONFLICT(user_id) DO UPDATE SET code=excluded.code, expires=excluded.expires, tries=0",
                 (uid, code, time.time() + 600), mark_dirty=False)
        try:
            await hub.tg.send_message(uid, f"🔐 קוד הכניסה שלך: {code}\nתקף ל-10 דקות. אל תשתף אותו.")
        except TGError:
            raise HTTPException(400, "לא הצלחתי לשלוח הודעה. שלח /start לבוט ונסה שוב.")
        return generic

    @app.post("/api/auth/verify")
    async def auth_verify(body: OtpVerify, request: Request):
        hub: Hub = hub_of(request)
        row = hub.db.one("SELECT * FROM otp WHERE user_id=?", (body.user_id,))
        if not row or row["expires"] < time.time() or row["tries"] >= 5:
            raise HTTPException(401, "הקוד לא תקף. בקש קוד חדש.")
        if body.code.strip() != row["code"]:
            hub.db.x("UPDATE otp SET tries=tries+1 WHERE user_id=?", (body.user_id,), mark_dirty=False)
            raise HTTPException(401, "קוד שגוי")
        hub.db.x("DELETE FROM otp WHERE user_id=?", (body.user_id,), mark_dirty=False)
        return {"token": make_token(s.secret_key, body.user_id), "is_admin": hub.is_admin(body.user_id)}

    # ---- signing in outside Telegram (the Android app / a browser): one tap of approval in the bot
    @app.get("/api/app/info")
    async def app_info(request: Request):
        return {"bot": await hub_of(request).bot_username(), "version": APP_VERSION}

    @app.post("/api/auth/link")
    async def auth_link(request: Request):
        hub: Hub = hub_of(request)
        bot = await hub.bot_username()
        if not bot:
            raise HTTPException(503, "הבוט לא זמין כרגע. נסו שוב בעוד רגע.")
        try:
            code = applogin.new_code(hub.db)
        except applogin.LoginError as e:
            raise HTTPException(e.status, str(e))
        return {"code": code, "url": f"https://t.me/{bot}?start=applogin_{code}", "expires": applogin.TTL}

    @app.get("/api/auth/link/{code}")
    async def auth_link_poll(code: str, request: Request):
        hub: Hub = hub_of(request)
        try:
            r = applogin.poll(hub.db, code, s.secret_key, hub.is_allowed)
        except applogin.LoginError as e:
            raise HTTPException(e.status, str(e))
        if r["status"] == "ok":
            r["is_admin"] = hub.is_admin(r.pop("user_id"))
        return r

    # ------------------------------------------------------------ user API
    @app.get("/api/credits")
    async def api_credits():
        return {"credits": credits_json(), "version": APP_VERSION}

    @app.get("/api/features")
    async def api_features(request: Request, user: dict = Depends(current_user)):
        """Which built features are on: the apps hide what is off."""
        fl = hub_of(request).features
        return {"flags": fl.public(), "welcome": fl.on("custom_welcome"), "credits": fl.on("credits_footer")}

    @app.get("/api/admin/features")
    async def admin_features(request: Request, user: dict = Depends(admin_user)):
        fl = hub_of(request).features
        return {"cats": [{"id": k, "title": v[0]} for k, v in features.CATS.items()], "items": fl.view(), "counts": fl.counts()}

    @app.post("/api/admin/features/{fid}")
    async def admin_feature_set(fid: str, body: FeatureReq, request: Request, user: dict = Depends(admin_user)):
        fl = hub_of(request).features
        try:
            if body.reset:
                fl.reset(fid)
            if body.state:
                fl.set_state(fid, body.state)
            if body.cfg:
                fl.set_cfg(fid, **body.cfg)
        except KeyError:
            raise HTTPException(404, "רעיון לא מוכר")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return next(i for i in fl.view() if i["id"] == fid)

    @app.get("/api/me")
    async def me(request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        return {**user, "ai_ready": hub.router.has_any_key(), "version": APP_VERSION,
                "can_download": s.enable_downloads and (user["is_admin"] or not s.download_admin_only),
                "can_video": user["is_admin"] or not s.video_admin_only,
                "can_apk": hub.apk.can_use(user["id"]),
                "music": hub.music.access(user["id"]),
                "files": hub.db.one("SELECT COUNT(*) c FROM files")["c"]}

    @app.get("/api/search")
    async def api_search(request: Request, q: str = "", limit: int = 30, user: dict = Depends(current_user)):
        return {"results": filelib.search(hub_of(request).db, q, min(max(limit, 1), 50))}

    @app.post("/api/send")
    async def api_send(body: SendReq, request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        try:
            name = await filelib.send_file(hub.tg, hub.db, body.id, user["id"], s.send_mode)
        except LookupError:
            raise HTTPException(404, "הקובץ לא נמצא")
        except TGError:
            raise HTTPException(502, "השליחה נכשלה. ודא שהתחלת שיחה עם הבוט (/start) ושהקובץ עדיין קיים.")
        return {"ok": True, "name": name}

    @app.post("/api/chat")
    async def api_chat(body: ChatReq, request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        text = body.message.strip()[:4000]
        if not text:
            raise HTTPException(400, "הודעה ריקה")
        try:
            return await hub.chat(user["id"], text)
        except RateLimited:
            raise HTTPException(429, "יותר מדי הודעות. נסה שוב בעוד דקה.")
        except AllProvidersFailed as e:
            detail = ("כל מנועי ה-AI לא זמינים כרגע."
                      + (" בדוק את מסך הניהול: חסרים מפתחות או שהמכסה נגמרה." if user["is_admin"] else ""))
            return JSONResponse({"detail": detail, "attempts": e.attempts if user["is_admin"] else []}, 503)

    @app.post("/api/chat/reset")
    async def api_reset(request: Request, user: dict = Depends(current_user)):
        hub_of(request).reset_history(user["id"])
        return {"ok": True}

    # ------------------------------------------------------------ jobs (download / clip / video)
    def _job(fn):
        try:
            return {"id": fn().id}
        except (JobError, MediaError) as e:
            raise HTTPException(400, str(e))

    @app.get("/api/jobs")
    async def jobs_list(request: Request, user: dict = Depends(current_user)):
        return {"jobs": hub_of(request).jobs.list(user["id"])}

    @app.post("/api/jobs/download")
    async def jobs_download(body: DownloadReq, request: Request, user: dict = Depends(current_user)):
        return _job(lambda: hub_of(request).jobs.start_download(user["id"], body.url, body.audio))

    @app.post("/api/jobs/clip")
    async def jobs_clip(body: ClipReq, request: Request, user: dict = Depends(current_user)):
        return _job(lambda: hub_of(request).jobs.start_clip(user["id"], body.url, body.start, body.end))

    @app.post("/api/jobs/video")
    async def jobs_video(body: VideoReq, request: Request, user: dict = Depends(current_user)):
        return _job(lambda: hub_of(request).jobs.start_video(user["id"], body.topic, body.lang, body.scenes, body.style))

    @app.post("/api/jobs/{jid}/cancel")
    async def jobs_cancel(jid: int, request: Request, user: dict = Depends(current_user)):
        return {"ok": hub_of(request).jobs.cancel(user["id"], jid)}

    # ------------------------------------------------------------ phone control (admin only, human-in-the-loop)
    async def _ph(coro):
        try:
            return await coro
        except PhoneError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/phone/status")
    async def phone_status(request: Request, user: dict = Depends(admin_user)):
        ph = hub_of(request).phone
        return {**ph.status(), "enabled": s.phone_enabled, "device": s.phone_serial or ("מדומה" if s.phone_fake else "adb"),
                "allowed_apps": s.phone_allowed_apps}

    @app.post("/api/phone/start")
    async def phone_start(body: PhoneStart, request: Request, user: dict = Depends(admin_user)):
        return {"sid": await _ph(hub_of(request).phone.start(body.goal, user["id"], body.mode))}

    @app.post("/api/phone/approve")
    async def phone_approve(body: PhoneStep, request: Request, user: dict = Depends(admin_user)):
        await _ph(hub_of(request).phone.approve(body.step))
        return {"ok": True}

    @app.post("/api/phone/reject")
    async def phone_reject(body: PhoneStep, request: Request, user: dict = Depends(admin_user)):
        await _ph(hub_of(request).phone.reject(body.step, body.note))
        return {"ok": True}

    @app.post("/api/phone/retry")
    async def phone_retry(body: PhoneStep, request: Request, user: dict = Depends(admin_user)):
        await _ph(hub_of(request).phone.retry(body.step))
        return {"ok": True}

    @app.post("/api/phone/guide")
    async def phone_guide(body: PhoneText, request: Request, user: dict = Depends(admin_user)):
        await _ph(hub_of(request).phone.guide(body.text))
        return {"ok": True}

    @app.post("/api/phone/stop")
    async def phone_stop(request: Request, user: dict = Depends(admin_user)):
        await hub_of(request).phone.stop("עצירת חירום מלוח הבקרה")
        return {"ok": True}

    @app.post("/api/phone/manual")
    async def phone_manual(body: PhoneManual, request: Request, user: dict = Depends(admin_user)):
        await _ph(hub_of(request).phone.manual(body.on))
        return {"ok": True}

    @app.post("/api/phone/manual-action")
    async def phone_manual_action(body: PhoneManualAct, request: Request, user: dict = Depends(admin_user)):
        kw = {"x": body.x, "y": body.y, "x2": body.x2, "y2": body.y2, "key": body.key, "text": body.text}
        try:
            await hub_of(request).phone.manual_action(body.kind, **kw)
        except (PhoneError, Exception) as e:  # noqa: BLE001 - DeviceError is shown as-is
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.get("/api/phone/log")
    async def phone_log(request: Request, sid: int = 0, limit: int = 200, user: dict = Depends(admin_user)):
        return {"log": hub_of(request).phone.audit(sid or None, min(limit, 500))}

    @app.get("/api/phone/screenshot")
    async def phone_screenshot(request: Request, user: dict = Depends(admin_user)):
        jpg = await _ph(hub_of(request).phone.snapshot(720))
        return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.websocket("/ws/phone")
    async def phone_ws(ws: WebSocket):
        """Live view + events. First message must authenticate: {"init_data": "..."} or {"token": "..."}."""
        await ws.accept()
        hub: Hub = ws.app.state.hub
        try:
            first = await asyncio.wait_for(ws.receive_json(), 10)
        except Exception:  # noqa: BLE001
            return await ws.close(code=4401)
        uid = uid_from(first.get("init_data"), first.get("token"))
        if not uid or not hub.is_admin(uid):
            return await ws.close(code=4403)
        ph = hub.phone
        q: asyncio.Queue = asyncio.Queue(maxsize=60)
        live = {"on": bool(first.get("live", True))}

        async def listener(ev: dict):
            out = {k: v for k, v in ev.items() if k != "jpg"}
            if ev.get("jpg"):
                out["jpg_b64"] = base64.b64encode(ev["jpg"]).decode()
            try:
                q.put_nowait(out)
            except asyncio.QueueFull:
                if ev["type"] != "frame":           # never drop decisions; drop frames
                    q.get_nowait()
                    q.put_nowait(out)

        async def sender():
            while True:
                await ws.send_json(await q.get())

        async def poller():                           # frames while the agent is NOT itself observing the screen
            if not s.phone_enabled:
                await ws.send_json({"type": "alert", "text": "שליטה בטלפון כבויה (PHONE_ENABLED=true)"})
                return
            while True:
                await asyncio.sleep(1.0)
                if live["on"] and ph.state in ("idle", "awaiting_approval", "needs_help", "manual", "done", "stopped", "error"):
                    try:
                        jpg = await ph.snapshot(480)
                        await ws.send_json({"type": "frame", "state": ph.state, "jpg_b64": base64.b64encode(jpg).decode()})
                    except PhoneError as e:
                        await ws.send_json({"type": "alert", "text": str(e)})
                        await asyncio.sleep(4)

        ph.add_listener(listener)
        tasks = [asyncio.create_task(sender()), asyncio.create_task(poller())]
        try:
            await ws.send_json({"type": "hello", **ph.status()})
            while True:
                msg = await ws.receive_json()
                if "live" in msg:
                    live["on"] = bool(msg["live"])
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            ph.remove_listener(listener)
            for t in tasks:
                t.cancel()

    # ------------------------------------------------------------ model picker (every user)
    @app.get("/api/models")
    async def models_menu(request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        cat = hub.router.catalog(admin=user["is_admin"], paid_for_all=s.paid_models_for_all)
        pref = hub.model_pref(user["id"])
        return {"models": cat, "current": {"provider_id": pref[0], "model": pref[1]} if pref else None,
                "paid_admin_only": not s.paid_models_for_all}

    @app.post("/api/models/select")
    async def models_select(body: ModelPick, request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        if not body.provider_id:
            hub.router.set_pref(user["id"], None)
            return {"ok": True, "current": None}
        cat = hub.router.catalog(admin=user["is_admin"], paid_for_all=s.paid_models_for_all)
        if not any(c["provider_id"] == body.provider_id and c["model"] == body.model for c in cat):
            raise HTTPException(403, "המודל לא זמין לך")
        hub.router.set_pref(user["id"], body.provider_id, body.model)
        return {"ok": True, "current": {"provider_id": body.provider_id, "model": body.model}}

    # ------------------------------------------------------------ movies (mini app)
    @app.get("/api/movies/home")
    async def movies_home(request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        out = await asyncio.to_thread(hub.movies.home)
        out["is_admin"] = user["is_admin"]
        out["can_send_groups"] = hub.tguser.configured()
        return out

    @app.get("/api/movies/browse")
    async def movies_browse(request: Request, q: str = "", genre: int = 0, group: str = "", type: str = "",
                            sort: str = "new", offset: int = 0, limit: int = 30, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        return await asyncio.to_thread(hub.movies.browse, q[:100], genre or None, group[:30], type, sort,
                                       max(offset, 0), limit)

    @app.get("/api/movies/item/{mid}")
    async def movies_item(mid: int, request: Request, user: dict = Depends(current_user)):
        it = hub_of(request).movies.item(mid)
        if not it:
            raise HTTPException(404, "הכותר לא נמצא")
        return it

    @app.post("/api/movies/send")
    async def movies_send(body: MovieSend, request: Request, user: dict = Depends(current_user)):
        try:
            name = await hub_of(request).movies.send(body.source_id, user["id"])
        except MovieError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "name": name}

    @app.get("/api/movies/thumb/{mid}")
    async def movies_thumb(mid: int, request: Request, t: str = ""):
        """No auth header possible on <img>: the URL carries a signature that only listed cards get."""
        mv = hub_of(request).movies
        if not t or not hmac.compare_digest(t, mv.thumb_sig(mid)):
            raise HTTPException(403)
        data = await mv.thumb(mid)
        if not data:
            raise HTTPException(404)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=604800"})

    @app.post("/api/admin/movies/{mid}/hide")
    async def movies_hide(mid: int, request: Request, user: dict = Depends(admin_user)):
        hub_of(request).movies.hide(mid, True)
        return {"ok": True}

    @app.get("/api/admin/movies/status")
    async def movies_status(request: Request, user: dict = Depends(admin_user)):
        hub: Hub = hub_of(request)
        job = hub.jobs.active("catalog")
        return {**hub.movies.stats(), "job": job.public() if job else None, "tg_connected": hub.tguser.configured()}

    @app.post("/api/admin/movies/rebuild")
    async def movies_rebuild(body: CatalogReq, request: Request, user: dict = Depends(admin_user)):
        return _job(lambda: hub_of(request).jobs.start_catalog(user["id"], body.full, body.scan))

    @app.post("/api/admin/tmdb")
    async def tmdb_key(body: TmdbReq, request: Request, user: dict = Depends(admin_user)):
        hub: Hub = hub_of(request)
        try:
            hub.movies.set_tmdb_key(body.key)
            await hub.movies.tmdb().check()
        except MovieError as e:
            raise HTTPException(400, str(e))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"המפתח נשמר, אבל הבדיקה מול TMDB נכשלה: {str(e)[:120]}")
        job = hub.jobs.start_catalog(user["id"], scan=False)
        return {"ok": True, "job": job.id}

    @app.post("/api/admin/models/refresh")
    async def models_refresh(request: Request, user: dict = Depends(admin_user)):
        return {"changes": await hub_of(request).router.refresh_models()}

    @app.post("/api/admin/models/auto")
    async def models_auto(body: PhoneManual, request: Request, user: dict = Depends(admin_user)):
        hub_of(request).router.set_auto_upgrade(body.on)
        return {"ok": True, "on": body.on}

    # ------------------------------------------------------------ admin API
    @app.get("/api/admin/presets")
    async def presets(user: dict = Depends(admin_user)):
        return {k: {kk: vv for kk, vv in v.items()} for k, v in PRESETS.items()}

    @app.get("/api/admin/providers")
    async def providers(request: Request, user: dict = Depends(admin_user)):
        return {"providers": hub_of(request).router.list_providers()}

    @app.post("/api/admin/providers")
    async def add_provider(body: ProviderReq, request: Request, user: dict = Depends(admin_user)):
        r = hub_of(request).router
        try:
            if body.preset and body.preset != "custom":
                pid = r.add_from_preset(body.preset, body.key, body.label)
                if body.model or body.priority is not None:
                    r.update_provider(pid, model=body.model, priority=body.priority)
            else:
                pid = r.add_provider(body.name or "", body.type or "openai", body.base_url or "",
                                     body.model or "", body.priority if body.priority is not None else 100)
                if body.key:
                    r.add_key(pid, body.key, body.label)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"id": pid}

    @app.patch("/api/admin/providers/{pid}")
    async def patch_provider(pid: int, body: ProviderPatch, request: Request, user: dict = Depends(admin_user)):
        r = hub_of(request).router
        try:
            r.update_provider(pid, name=body.name, base_url=body.base_url, model=body.model, priority=body.priority,
                              enabled=None if body.enabled is None else int(body.enabled), tier=body.tier,
                              price_in=body.price_in, price_out=body.price_out, daily_limit=body.daily_limit)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.delete("/api/admin/providers/{pid}")
    async def del_provider(pid: int, request: Request, user: dict = Depends(admin_user)):
        hub_of(request).router.delete_provider(pid)
        return {"ok": True}

    @app.post("/api/admin/providers/{pid}/keys")
    async def add_key(pid: int, body: KeyReq, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"id": hub_of(request).router.add_key(pid, body.key, body.label)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.patch("/api/admin/keys/{kid}")
    async def patch_key(kid: int, body: KeyPatch, request: Request, user: dict = Depends(admin_user)):
        hub_of(request).router.update_key(kid, body.enabled, body.label, body.reset)
        return {"ok": True}

    @app.delete("/api/admin/keys/{kid}")
    async def del_key(kid: int, request: Request, user: dict = Depends(admin_user)):
        hub_of(request).router.delete_key(kid)
        return {"ok": True}

    @app.post("/api/admin/providers/{pid}/test")
    async def test_provider(pid: int, request: Request, user: dict = Depends(admin_user)):
        return await hub_of(request).router.test_provider(pid)

    @app.get("/api/admin/providers/{pid}/models")
    async def models(pid: int, request: Request, user: dict = Depends(admin_user)):
        try:
            return {"models": await hub_of(request).router.list_models(pid)}
        except ValueError as e:
            raise HTTPException(400, str(e))
        except ProviderError as e:
            raise HTTPException(502, f"{e.status}: {e.message}")

    @app.get("/api/admin/dashboard")
    async def dashboard(request: Request, user: dict = Depends(admin_user)):
        return insights.dashboard(hub_of(request))

    @app.get("/api/admin/routing")
    async def routing_get(request: Request, user: dict = Depends(admin_user)):
        from .ai.smart import MODE_HE, MODES
        return {"mode": hub_of(request).router.mode(), "modes": [{"id": m, "label": MODE_HE[m]} for m in MODES]}

    @app.post("/api/admin/routing")
    async def routing_set(body: RoutingReq, request: Request, user: dict = Depends(admin_user)):
        try:
            hub_of(request).router.set_mode(body.mode)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.get("/api/admin/usage")
    async def usage(request: Request, user: dict = Depends(admin_user)):
        return {"usage": hub_of(request).router.usage_report()}

    @app.get("/api/admin/conversations")
    async def conv_users(request: Request, user: dict = Depends(admin_user)):
        return {"users": conversations.users(hub_of(request).db, 50)}

    @app.get("/api/admin/conversations/{uid}")
    async def conv_messages(uid: int, request: Request, q: str = "", limit: int = 50, before_id: int = 0,
                            user: dict = Depends(admin_user)):
        return {"messages": conversations.messages(hub_of(request).db, uid, limit, before_id, q)}

    @app.delete("/api/admin/conversations/{uid}")
    async def conv_forget(uid: int, request: Request, user: dict = Depends(admin_user)):
        return {"deleted": conversations.forget(hub_of(request).db, uid)}

    @app.get("/api/history")
    async def my_history(request: Request, limit: int = 30, before_id: int = 0, user: dict = Depends(current_user)):
        return {"messages": conversations.messages(hub_of(request).db, user["id"], limit, before_id)}

    @app.delete("/api/history")
    async def my_history_forget(request: Request, user: dict = Depends(current_user)):
        return {"deleted": conversations.forget(hub_of(request).db, user["id"])}

    # ---- Telegram group history (scanned with your own account)
    @app.get("/api/admin/groups")
    async def groups_list(request: Request, user: dict = Depends(admin_user)):
        hub = hub_of(request)
        return {"configured": hub.tguser.configured(), "groups": tgstore.groups(hub.db)}

    @app.get("/api/admin/groups/{chat_id}/messages")
    async def group_messages(chat_id: int, request: Request, after_id: int = 0, limit: int = 100, q: str = "",
                             user: dict = Depends(admin_user)):
        """Chronological, paginated: pass the last msg_id you received as after_id to get the next page."""
        return {"messages": tgstore.messages(hub_of(request).db, chat_id, after_id, limit, q)}

    @app.post("/api/admin/groups/sync")
    async def group_sync(body: DownloadReq, request: Request, user: dict = Depends(admin_user)):
        return _job(lambda: hub_of(request).jobs.start_sync(user["id"], body.url))

    @app.delete("/api/admin/groups/{chat_id}")
    async def group_forget(chat_id: int, request: Request, user: dict = Depends(admin_user)):
        return {"deleted": tgstore.forget(hub_of(request).db, chat_id)}

    @app.get("/api/admin/stats")
    async def stats(request: Request, user: dict = Depends(admin_user)):
        db = hub_of(request).db
        return {"files": db.one("SELECT COUNT(*) c FROM files")["c"],
                "bytes": db.one("SELECT COALESCE(SUM(size),0) c FROM files")["c"]}

    @app.delete("/api/admin/files/{fid}")
    async def del_file(fid: int, request: Request, user: dict = Depends(admin_user)):
        hub_of(request).db.x("DELETE FROM files WHERE id=?", (fid,))
        return {"ok": True}

    @app.post("/api/admin/backup")
    async def backup_now(request: Request, user: dict = Depends(admin_user)):
        await request.app.state.bot.send_backup(user["id"])
        return {"ok": True}

    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


# ---------------------------------------------------------------- background jobs
async def _setup_telegram(s: Settings, tg: TG) -> None:
    try:
        await tg.call("setWebhook", url=s.public_url + s.webhook_path, secret_token=s.webhook_secret,
                      allowed_updates=["message", "callback_query", "channel_post", "my_chat_member"],
                      drop_pending_updates=True)
        await tg.call("setChatMenuButton", menu_button={
            "type": "web_app", "text": "🎬 סרטים", "web_app": {"url": s.public_url + "/movies.html"}})
        log.info("webhook set to %s", s.public_url + s.webhook_path)
    except TGError as e:
        log.error("telegram setup failed: %s", e)
    await _setup_commands(tg, s.admin_ids, s.apk_access == "users")


async def _backup_loop(app: FastAPI) -> None:
    """Free hosts wipe the disk on restart. Every 30 min, if something changed, DM a backup to the first admin."""
    hub: Hub = app.state.hub
    admin = sorted(hub.s.admin_ids)[0]
    while True:
        await asyncio.sleep(1800)
        try:
            if hub.db.dirty:
                await app.state.bot.send_backup(admin)
        except Exception as e:  # noqa: BLE001
            log.warning("auto-backup failed: %s", e)


app = create_app()
