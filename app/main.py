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
from .security import make_token, new_code, read_token, read_token_full, validate_init_data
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
        from .fast import make_client
        http = client or make_client()                          # 2.31.0 fast_replies: long keep-alive to Telegram
        db = DB(s.db_path)
        tg = TG(s.bot_token, http)
        router = AIRouter(db, s.secret_key, http, s.ai_timeout)
        hub = Hub(s, db, tg, router)
        hub.jobs = Jobs(hub)
        if client is None and features.on("request_timeouts"):     # wave 8: one timeout for every outside call
            http.timeout = httpx.Timeout(30.0, connect=10.0)
        app.state.hub = hub
        app.state.bot = Bot(hub)
        from .fast import FastAck, LoopWatch
        hub.fast = tg.fast = FastAck(tg)                            # 2.31.0 fast_replies
        hub.loopwatch = LoopWatch()
        hub.loopwatch.current = lambda: ", ".join(f"{j.kind}#{j.id}" for j in hub.jobs.items.values() if j.status == "running")[:120]
        from .media import mtproto
        from .security import decrypt as _dec, encrypt as _enc

        def _ms_get() -> str:
            raw = db.meta_get("mtproto_bot_session", "")
            try:
                return _dec(s.secret_key, raw) if raw else ""
            except ValueError:
                return ""
        mtproto.install(None, (_ms_get, lambda v: db.meta_set("mtproto_bot_session", _enc(s.secret_key, v))))
        await hub.selfdev.boot()
        app.state.http = http
        app.state.tasks = set()

        if s.ai_keys_seed and not db.meta_get("seeded"):
            n = router.seed(s.ai_keys_seed)
            db.meta_set("seeded", "1")
            log.info("seeded %d AI keys", n)

        from . import tmpclean
        stag = 60 if features.on("startup_stagger") else 0         # wave 8: the bot answers first, heavy loops start later

        async def later(coro, delay=stag):
            if delay:
                await asyncio.sleep(delay)
            return await coro
        bg = [asyncio.create_task(hub.loopwatch.run()), asyncio.create_task(_startup_models(hub)), asyncio.create_task(later(_catalog_loop(hub))),
              asyncio.create_task(_apk_loop(hub)), asyncio.create_task(tmpclean.loop(hub))]
        if s.bot_token:
            bg.append(asyncio.create_task(hub.music_follow_loop()))
            bg.append(asyncio.create_task(hub.community.loop()))     # wave 6: digests, disk, daily summary, quotes, channel news
            bg.append(asyncio.create_task(hub.notifs.loop()))        # wave 6 D: scheduled messages, reminders, user digests
            bg.append(asyncio.create_task(later(hub.groups.loop())))  # wave 7 A: scheduled scans, new groups
            bg.append(asyncio.create_task(later(hub.g2.loop())))      # 2.32.0: slow joins, dead groups
            bg.append(asyncio.create_task(later(hub.vault_copy.loop())))   # 2.34.0: posts and copies into the storage group
            bg.append(asyncio.create_task(later(hub.dedupe.loop())))       # 2.40.0: twins and links cleaned, next to sending
            bg.append(asyncio.create_task(later(hub.relayout.loop())))     # 2.40.3: episodes back to series, posts rebuilt
            bg.append(asyncio.create_task(later(hub.v239.loop())))         # 2.39.0: genres, adult, backfill, resumes
            bg.append(asyncio.create_task(later(hub.slim.loop())))         # 2.40.5: old pictures and group chatter are deleted
            bg.append(asyncio.create_task(later(hub.adultmove.loop())))    # 2.41.0: adult titles only in the adult vault
            bg.append(asyncio.create_task(later(hub.split.loop())))        # 2.42.0: huge titles split into real movies
            bg.append(asyncio.create_task(later(hub.seasons.loop())))      # 2.43.0: which series are whole
            bg.append(asyncio.create_task(later(hub.added.loop())))        # 2.43.0: what was added, in 📣
            bg.append(asyncio.create_task(later(hub.botjoin.loop())))      # 2.44.0: the bot joins the source groups
            bg.append(asyncio.create_task(later(hub.scansetup.loop())))    # 2.45.0: the scan account joins where it must
            bg.append(asyncio.create_task(later(hub.scansetup.watch_loop())))  # 2.46.0: approvals seen within 2 minutes
            bg.append(asyncio.create_task(later(hub.origrecap.loop())))        # 2.49.0: original captions, also the old ones
            bg.append(asyncio.create_task(later(hub.anon.loop())))             # 2.50.0: anonymous stays on (new helpers too)
            bg.append(asyncio.create_task(later(hub.crew.loop())))             # 2.51.0: a make-all-bots run goes on after a restart
            bg.append(asyncio.create_task(later(hub.adulthunt.loop())))        # 2.51.0: adult titles from TMDB, looked for
            bg.append(asyncio.create_task(later(hub.titlefix.loop())))         # 2.51.1: wrongly matched files, once
            bg.append(asyncio.create_task(later(hub.trusted.loop())))          # 2.51.6: safe groups decide, twins follow
            bg.append(asyncio.create_task(later(hub.scangroups.loop())))       # 2.51.2: the scan account's own groups
            bg.append(asyncio.create_task(later(hub.placefix.loop())))         # 2.51.4: out of General / the adult group
            bg.append(asyncio.create_task(hub.perf.loop()))          # wave 8 B: guards, file checks, cache prune
            bg.append(asyncio.create_task(hub.more.loop()))          # wave 7 C: scheduled broadcasts
            bg.append(asyncio.create_task(hub.aix.loop()))           # wave 8 A: weekly digests, night mood tags
            bg.append(asyncio.create_task(hub.adv.loop()))           # wave 9: schedules of switches, hourly snapshots
            bg.append(asyncio.create_task(hub.advm.loop()))          # wave 9 B: temporary switches, daily active users
            bg.append(asyncio.create_task(hub.advc.loop()))          # wave 9 C: git sync, the weekly sunset report
            bg.append(asyncio.create_task(hub.advd.loop()))          # wave 9 D: rollouts, experiments, pruning
            bg.append(asyncio.create_task(later(hub.advd.canary_loop())))   # wave 9 D: the canary bot (only with a token)
            bg.append(asyncio.create_task(hub.updater.report_on_start()))
            bg.append(asyncio.create_task(hub.selfsync.loop()))
        if s.admin_ids:
            bg.append(asyncio.create_task(hub.tguser.resume_live()))
            if features.on("scan_account_live") and hub.g2.scan_user.configured():     # 2.40.4: new files the second it
                bg.append(asyncio.create_task(hub.g2.scan_user.resume_live()))        # is posted, from its groups too
            bg.append(asyncio.create_task(app.state.bot.remote.announce_restart()))
            bg.append(asyncio.create_task(hub.cards.orphans()))     # cards that were live before the restart
            bg.append(asyncio.create_task(later(hub.tguser.autosync(sorted(s.admin_ids)[0]))))
        if s.bot_token and s.public_url:
            bg.append(asyncio.create_task(_setup_telegram(s, tg, hub.core)))
        elif s.bot_token:  # no public URL: long polling (Termux / home PC)
            bg.append(asyncio.create_task(_setup_commands(tg, s.admin_ids, s.apk_access == "users", core=hub.core)))
            bg.append(asyncio.create_task(poll_loop(app.state.bot, tg)))
        if s.bot_token and s.admin_ids:
            bg.append(asyncio.create_task(hub.tgbackup.loop()))     # 2.38.0: daily at 00:00 to Telegram, nothing kept here
        if features.on("config_schema"):                              # wave 8: settings that cannot work, said at start
            from .devtools import validate_settings
            issues = [i for i in validate_settings(s) if i["level"] == "bad"]
            for i in issues:
                log.error("config: %s: %s", i["name"], i["detail"])
            if issues and s.bot_token and s.admin_ids:
                bg.append(asyncio.create_task(later(hub.notify_admins("⚙️ הגדרות שלא יעבדו:\n" + "\n".join(f"• {i['name']}: {i['detail']}" for i in issues)), 90)))
        if s.secret_key in ("dev-secret-change-me", "") or len(s.secret_key) < 16:      # bug_default_secret
            log.error("SECRET_KEY is the default / too short: tokens can be forged. Set a random SECRET_KEY.")
            if s.bot_token and s.admin_ids and s.public_url:
                bg.append(asyncio.create_task(later(hub.notify_admins(
                    "🔴 SECRET_KEY הוא עדיין ברירת המחדל (או קצר מדי): אפשר לזייף כניסות לאפליקציה. הגדירו מחרוזת אקראית ארוכה "
                    "במשתנה SECRET_KEY. שימו לב: מפתחות ה-AI השמורים מוצפנים במפתח הנוכחי, אחרי ההחלפה צריך להוסיף אותם שוב."), 120)))
        yield
        try:                                                      # graceful_shutdown (wave 8): what was running is remembered
            hub.perf.save_shutdown()
        except Exception as e:  # noqa: BLE001
            log.warning("shutdown save: %s", e)
        for t in bg:
            t.cancel()
        if client is None:
            await http.aclose()

    app = FastAPI(title="TG Free Hub", lifespan=lifespan, docs_url=None, redoc_url=None)
    from .perf_web import FeatureGZip, PerfASGI
    from .sec_web import SecurityASGI
    from .adv_c_web import FeatureLimitASGI
    app.add_middleware(FeatureLimitASGI)                          # wave 9 C: a request ceiling and a time budget per idea
    app.add_middleware(PerfASGI)                                  # latency_metrics + api_response_cache (wave 8)
    try:                                                          # gzip_responses (wave 8): only while the switch is on
        import starlette.middleware.gzip  # noqa: F401 - FeatureGZip builds on it
        app.add_middleware(FeatureGZip)
    except Exception:  # noqa: BLE001
        pass
    app.add_middleware(SecurityASGI)                              # wave 8 C: headers, scraping, limits, hidden errors
    try:                                                          # cors_tighten (wave 8): the wide list, or only the bot's own address
        from .sec_web import FeatureCORS
        import starlette.middleware.cors  # noqa: F401 - FeatureCORS builds on it
        app.add_middleware(FeatureCORS, wide=s.cors_origins, public_url=s.public_url)
    except Exception:  # noqa: BLE001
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
            full = read_token_full(s.secret_key, authorization[7:].strip())
            uid = full[0] if full else None
            if not full:
                hub.admin.login_attempt("token", "?", False, "טוקן לא תקין או שפג")         # login_attempts
            if full and not hub.account.token_ok(full[0], full[1]):          # logout_all
                raise HTTPException(401, "יצאת מכל המכשירים. צריך להיכנס מחדש.")
            why = hub.sec.token_ok(full[0], full[1]) if full else ""          # session_expiry / token_rotation (wave 8)
            if why:
                raise HTTPException(401, why)
            if full and (features.on("suspicious_login") or features.on("dup_account_guard")):
                hub._spawn(hub.sec.on_app_seen(full[0], request))
            if full and not hub.admin.touch_session(full[0], authorization[7:].strip(), request.headers.get("user-agent", "")):
                raise HTTPException(401, "המכשיר הזה נותק מהחשבון. צריך להיכנס מחדש.")   # device_sessions
        if not uid:
            raise HTTPException(401, "לא מחובר")
        if not hub.is_allowed(uid):
            raise HTTPException(403, "אין לך הרשאה")
        if features.on("maintenance_mode") and not hub.is_admin(uid):
            raise HTTPException(503, str(features.cfg("maintenance_mode", "text")))
        target = hub.more.view_target(uid, request.headers.get("x-view-as"))          # view_as_user (wave 7): read only
        if target is not None:
            if getattr(request, "method", "GET") not in ("GET", "HEAD"):
                raise HTTPException(403, "👁 במצב צפייה כמשתמש אפשר רק להסתכל. צא מהמצב כדי לפעול.")
            hub.account.bind(target, None)
            from .restrict import set_viewer
            set_viewer(target)                                              # restrict: exactly what that user sees
            return {"id": target, "is_admin": False, "viewer": uid}
        hub.account.bind(uid, request.headers.get("x-profile"))              # multi_profiles (kids profile -> kids filter)
        hub.account.touch(uid)
        from .restrict import set_viewer
        set_viewer(uid)                                                     # 2.31.0 restrict: this request's view
        return {"id": uid, "is_admin": hub.is_admin(uid)}

    def _gate(request: Request, uid: int) -> None:
        """wave 8: admin_allowlist, csrf_admin, admin_2step, two_admin_approval, admin_action_confirm."""
        g = hub_of(request).sec.admin_gate(uid, getattr(request, "method", "GET"), getattr(getattr(request, "url", None), "path", ""),
                                           dict(getattr(request, "headers", {}) or {}))
        if g:
            raise HTTPException(g[0], g[1])

    async def admin_user(request: Request, user: dict = Depends(current_user)) -> dict:
        if not user["is_admin"]:
            raise HTTPException(403, "למנהלים בלבד")
        _gate(request, user["id"])
        if getattr(request, "method", "GET") not in ("GET", "HEAD"):          # audit_log: who changed what, when
            hub_of(request).admin.audit(user["id"], f"{request.method} {request.url.path}")
        return user

    async def editor_user(request: Request, user: dict = Depends(current_user)) -> dict:
        """roles: a content editor may use the catalog tools (an admin too)."""
        hub = hub_of(request)
        if not user["is_admin"] and not hub.admin.can_edit(user["id"]):
            raise HTTPException(403, "לעורכי תוכן ולמנהלים בלבד")
        _gate(request, user["id"])
        if getattr(request, "method", "GET") not in ("GET", "HEAD"):
            hub.admin.audit(user["id"], f"{request.method} {request.url.path}")
        return user

    from .apk.web import register as _register_apk
    _register_apk(app, hub_of, current_user)          # /api/apk/* for web/apk.html
    from .music.web import register as _register_music
    from .music.web_extra import register as _register_music_x
    _register_music_x(app, hub_of, current_user, admin_user)   # wave 5: /api/music/* extras (before the old routes)
    _register_music(app, hub_of, current_user)        # /api/music/* for web/music.html, /api/prefs/download
    from .registry.web import register as _register_core
    _register_core(app, hub_of, current_user, admin_user)
    from .community_web import register as _register_community
    _register_community(app, hub_of, current_user, admin_user)      # wave 6 A
    from .account_web import register as _register_account
    _register_account(app, hub_of, current_user, admin_user)        # wave 6 D
    from .groups_web import register as _register_groups
    _register_groups(app, hub_of, admin_user)                       # wave 7 A (before /api/admin/groups/{chat_id})
    from .sources_web import register as _register_sources
    _register_sources(app, hub_of, admin_user)                      # 2.30.0 content_sources
    from .apk_x_web import register as _register_apkx
    _register_apkx(app, hub_of, current_user, admin_user)           # wave 10: /api/app/apps, /api/client-log, push, assetlinks
    from .adv_d_web import register as _register_advd
    _register_advd(app, hub_of, current_user, admin_user)           # wave 9 D: /api/admin/advd/*, /api/ui/heat|trail
    from .adv_c_web import register as _register_advc
    _register_advc(app, hub_of, current_user, admin_user)           # wave 9 C: /api/admin/advc/*, /api/ext/*, /api/public/features
    from .adv_more_web import register as _register_advm
    _register_advm(app, hub_of, current_user, admin_user)           # wave 9 B: /api/admin/advm/*, /api/ui/*
    from .adv_web import register as _register_adv
    _register_adv(app, hub_of, current_user, admin_user)            # wave 9: /api/admin/adv/*
    from .dev_web import register as _register_dev
    _register_dev(app, hub_of, current_user, admin_user)            # wave 8 D: /metrics, the developer tab
    from .sec_web import register as _register_sec
    _register_sec(app, hub_of, current_user, admin_user)            # wave 8 C: security and privacy
    from .perf_web import register as _register_perf
    _register_perf(app, hub_of, current_user, admin_user)           # wave 8 B: pictures, server status
    from .ai_x_web import register as _register_aix
    _register_aix(app, hub_of, current_user, admin_user)            # wave 8 A: AI and smarts
    from .admin_more_web import register as _register_more
    _register_more(app, hub_of, admin_user)                         # wave 7 C + D (before /api/admin/broadcast/{bid})
    from .admin_web import register as _register_adminx
    _register_adminx(app, hub_of, admin_user)                       # wave 7 B: the 🛠 tools tab
    from .movies.search_web import register as _register_search
    _register_search(app, hub_of, current_user)                   # wave 6 C (before /api/movies/{mid})
    from .movies.web_extra import register as _register_mv, register_admin_tools as _register_mv_admin
    _register_mv_admin(app, hub_of, current_user, editor_user)  # wave 4 B: catalog tools (editors too, wave 7 roles)
    _register_mv(app, hub_of, current_user, admin_user)        # wave 4: /api/movies/* personal, discovery, extras   # /api/ui-manifest, /api/admin/features|layouts|user-control, /api/me/prefs

    from .restrict_web import register as _register_restrict
    _register_restrict(app, hub_of, current_user)                 # 2.31.0: the owner's settings (genres, 18+)
    from .v232_web import register as _register_232
    _register_232(app, hub_of, admin_user)                        # 2.32.0: review queue, filter rules, full scans
    from .v233_web import register as _register_233
    _register_233(app, hub_of, current_user)                      # 2.33.0: watching, format check, subtitles, ✏️
    from .v234_web import register as _register_234
    _register_234(app, hub_of, current_user, admin_user)          # 2.34.0: categories, actors, genre combos, Asia, the phone's copy
    from .v235_web import register as _register_235
    _register_235(app, hub_of, current_user)                      # 2.35.0: identify a movie from a picture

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
        wait = hub.sec.login_allowed(request)                                          # ip_throttle_login (wave 8)
        if wait:
            raise HTTPException(429, f"יותר מדי ניסיונות כניסה שנכשלו. נסו שוב בעוד {int(wait // 60) + 1} דקות.")
        try:
            r = applogin.poll(hub.db, code, s.secret_key, hub.is_allowed)
        except applogin.LoginError as e:
            hub.admin.login_attempt("app_link", code[:8], False, str(e))                 # login_attempts
            if e.status in (400, 403, 404):
                hub.sec.login_failed(request)
            raise HTTPException(e.status, str(e))
        if r["status"] == "ok":
            uid = r.pop("user_id")
            hub.admin.login_attempt("app_link", str(uid), True)
            r["is_admin"] = hub.is_admin(uid)
        elif r["status"] == "denied":
            hub.admin.login_attempt("app_link", code[:8], False, "נדחה בבוט")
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


    @app.get("/api/me")
    async def me(request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        return {**user, "ai_ready": hub.router.has_any_key(), "version": APP_VERSION,
                "can_download": s.enable_downloads and (user["is_admin"] or not s.download_admin_only),
                "can_video": user["is_admin"] or not s.video_admin_only,
                "can_apk": hub.apk.can_use(user["id"]),
                "music": hub.music.access(user["id"]),
                "is_owner": hub.restrict.is_owner(user["id"]),                 # 2.31.0: the owner's settings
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
        from .ai_x import AILimit
        try:
            return await hub.chat(user["id"], text)
        except AILimit as e:                                     # ai_rate_limit_user (wave 8)
            raise HTTPException(429, str(e))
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
        if request.query_params.get("first") and features.on("home_progressive"):   # wave 8: the top first, the rest after
            out = dict(out, rows=out.get("rows", [])[:2], partial=True)
        out["is_admin"] = user["is_admin"]
        out["can_send_groups"] = hub.tguser.configured()
        return hub.more.demo(user["id"], out)                     # wave 7: demo_mode

    @app.get("/api/movies/surprise")
    async def movies_surprise(request: Request, user: dict = Depends(current_user)):
        from . import wave3
        if not features.on("surprise_me"):
            raise HTTPException(404, "התכונה כבויה כרגע")
        r = await asyncio.to_thread(wave3.surprise, hub_of(request).db, user["id"])
        return r or {"id": 0}

    @app.get("/api/movies/resolve")
    async def movies_resolve(request: Request, url: str = "", user: dict = Depends(current_user)):
        from . import wave3
        if not features.on("paste_to_search"):
            raise HTTPException(404, "התכונה כבויה כרגע")
        return {"id": await wave3.resolve_link(hub_of(request), url[:300])}

    @app.post("/api/feedback")
    async def feedback(body: ChatReq, request: Request, user: dict = Depends(current_user)):
        if not features.on("quick_feedback_btn"):
            raise HTTPException(404, "התכונה כבויה כרגע")
        text = " ".join(body.message.split())[:1000]
        if len(text) < 2:
            raise HTTPException(400, "ההודעה ריקה")
        hub: Hub = hub_of(request)
        try:
            hub.rate_limit(-abs(user["id"]) - 10**12, 5)      # up to 5 a minute, separately from the AI limit
        except RateLimited:
            raise HTTPException(429, "שלחת הרבה משובים. נסה שוב בעוד דקה.")
        if features.on("feedback_form"):                  # wave 6: kept in the admin's list too
            try:
                hub.community.add_feedback(user["id"], text)
            except ValueError:
                pass
        await hub.notify_admins(f"💬 משוב ממשתמש {user['id']}:\n{text}")
        return {"ok": True}

    @app.get("/api/movies/item/{mid}")
    async def movies_item(mid: int, request: Request, user: dict = Depends(current_user)):
        hub: Hub = hub_of(request)
        it = hub.movies.item(mid)
        if not it:
            raise HTTPException(404, "הכותר לא נמצא")
        if hub.sec.age_needed(user["id"], mid):                    # age_gate (wave 8): 18+ titles ask once
            return {"id": mid, "title": it["title"], "type": it["type"], "age_gate": True, "sources": [], "seasons": []}
        if not user["is_admin"] or not features.on("movie_notes"):
            it.pop("note", None)                       # internal notes: admins only
        if features.on("pick_quality_auto") and it.get("sources") and it["type"] != "series":
            from . import prefs as dlprefs
            best = hub.movies.personal.best_source(it["sources"], str(dlprefs.get(hub, user["id"]).get("video", "")) + "p")
            it["preferred"] = best["id"] if best else None
        return hub.more.demo(user["id"], hub.account.sort_sources(user["id"], it))   # content_lang_pref (wave 6), demo_mode (wave 7)

    @app.post("/api/movies/send")
    async def movies_send(body: MovieSend, request: Request, user: dict = Depends(current_user)):
        hub_ = hub_of(request)
        srow = hub_.db.one("SELECT movie_id FROM movie_sources WHERE id=?", (body.source_id,))
        if srow and hub_.sec.age_needed(user["id"], srow["movie_id"]):
            raise HTTPException(403, "צריך לאשר גיל 18+ לפני שליחה של הכותר הזה.")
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
        st = await asyncio.to_thread(hub.movies.stats)            # 2.36.0: off the bot's loop
        return {**st, "job": job.public() if job else None, "tg_connected": hub.tguser.configured()}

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
        # 2.51.3: in a thread - while a catalog build holds the database, it waited there and stopped the whole bot
        return await asyncio.to_thread(insights.dashboard, hub_of(request))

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
    async def group_messages(chat_id: int, request: Request, after_id: int = 0, limit: int = 100,
                             user: dict = Depends(admin_user)):
        """Chronological, paginated: pass the last msg_id you received as after_id to get the next page."""
        return {"messages": tgstore.messages(hub_of(request).db, chat_id, after_id, limit)}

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
        started = await request.app.state.bot.send_backup(user["id"])
        return {"ok": True, "started": bool(started),
                "message": "💾 הגיבוי מתחיל — הוא יגיע אליך בטלגרם" if started else "⏳ גיבוי כבר נשלח עכשיו"}

    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


# ---------------------------------------------------------------- background jobs
async def _setup_telegram(s: Settings, tg: TG, core=None) -> None:
    try:
        await tg.call("setWebhook", url=s.public_url + s.webhook_path, secret_token=s.webhook_secret,
                      allowed_updates=["message", "callback_query", "channel_post", "my_chat_member", "inline_query", "poll_answer"],
                      drop_pending_updates=True)
        await tg.call("setChatMenuButton", menu_button={
            "type": "web_app", "text": "🎬 סרטים", "web_app": {"url": s.public_url + "/movies.html"}})
        log.info("webhook set to %s", s.public_url + s.webhook_path)
    except TGError as e:
        log.error("telegram setup failed: %s", e)
    await _setup_commands(tg, s.admin_ids, s.apk_access == "users", core=core)


app = create_app()
