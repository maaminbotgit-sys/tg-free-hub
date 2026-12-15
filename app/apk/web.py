"""The APK factory's web API, used by the Mini App page web/apk.html. Same rules as in the chat:
admins by default (or every allowed user when the admin opened it), each user with their own GitHub."""
from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import naming
from .factory import ApkError, check_url
from .github import GitHubError
from .source import MAX_ZIP, SourceError, detect, read_zip

MAX_PICTURE = 8 * 2**20


class TokenReq(BaseModel):
    token: str


class SettingsReq(BaseModel):
    private_default: bool


class CreateReq(BaseModel):
    name: str
    mode: str                      # url | zip | ai
    url: str = ""
    description: str = ""
    upload: str = ""               # the zip, sent before to /api/apk/upload
    icon: str = ""                 # a picture, sent before to /api/apk/upload
    slug: str = ""
    private: bool | None = None


class UpgradeReq(BaseModel):
    kind: str                      # ai | zip | url | icon | rebuild | java
    request: str = ""
    url: str = ""
    upload: str = ""
    icon: str = ""


def register(app, hub_of, current_user) -> None:
    def factory(request: Request):
        return hub_of(request).apk

    async def apk_user(request: Request, user: dict = Depends(current_user)) -> dict:
        if not factory(request).can_use(user["id"]):
            raise HTTPException(403, "בניית APK זמינה למנהלים בלבד.")
        return user

    def fail(e: Exception):
        if isinstance(e, GitHubError):
            raise HTTPException(400, e.he)
        raise HTTPException(400, str(e))

    @app.get("/api/apk/state")
    async def apk_state(request: Request, user: dict = Depends(apk_user)):
        f, uid = factory(request), user["id"]
        connected = bool(f.token(uid))
        apps = [f.app_view(r) for r in f.apps(uid)] if connected else []
        s = hub_of(request).s
        return {"connected": connected, "login": f.login(uid) if connected else "", "apps": apps,
                "private_default": f.private_default(uid), "self_url": s.public_url or "",
                "movies_ready": (s.public_url or "").startswith("https://"),
                "movies_app": (f.movies_row(uid) or {"id": 0})["id"] if connected else 0,
                "bot_apps": {k: (f.bot_app_row(uid, k) or {"id": 0})["id"] if connected else 0
                             for k in f.BOT_APPS if k != "admin" or user["is_admin"]},
                "token_url": "https://github.com/settings/tokens/new?scopes=repo,workflow&description=apk-factory-bot",
                "is_admin": user["is_admin"], "access": s.apk_access}

    @app.post("/api/apk/github")
    async def apk_connect(body: TokenReq, request: Request, user: dict = Depends(apk_user)):
        try:
            me = await factory(request).connect(user["id"], body.token)
        except ApkError as e:
            fail(e)
        return {"ok": True, "login": me["login"]}

    @app.post("/api/apk/github/off")
    async def apk_disconnect(request: Request, user: dict = Depends(apk_user)):
        factory(request).disconnect(user["id"])
        return {"ok": True}

    @app.post("/api/apk/settings")
    async def apk_settings(body: SettingsReq, request: Request, user: dict = Depends(apk_user)):
        factory(request).set_private_default(user["id"], body.private_default)
        return {"ok": True}

    @app.post("/api/apk/upload")
    async def apk_upload(request: Request, kind: str = "zip", user: dict = Depends(apk_user)):
        """The raw bytes of a zip or a picture (no multipart needed). Returns an id for the next request."""
        limit = MAX_ZIP if kind == "zip" else MAX_PICTURE
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(413, "הקובץ גדול מדי (zip עד 20MB, תמונה עד 8MB).")
        data = await request.body()
        if not data or len(data) > limit:
            raise HTTPException(413 if data else 400, "הקובץ ריק או גדול מדי.")
        out = {"id": factory(request).put_upload(user["id"], data), "size": len(data)}
        if kind == "zip":
            try:
                mode, files = detect(read_zip(data))
            except SourceError as e:
                raise HTTPException(400, str(e))
            out.update(mode=mode, files=len(files))
        return out

    @app.post("/api/apk/apps")
    async def apk_create(body: CreateReq, request: Request, user: dict = Depends(apk_user)):
        f, uid = factory(request), user["id"]
        try:
            f.gh(uid)
            mode, files, url = body.mode, None, ""
            if mode == "zip":
                data = f.get_upload(uid, body.upload)
                if not data:
                    raise ApkError("הקובץ לא הגיע לשרת. בחר אותו שוב.")
                mode, files = detect(read_zip(data))
            elif mode == "url":
                url = check_url(body.url)
            elif mode != "ai":
                raise ApkError("סוג מקור לא מוכר.")
            elif len(body.description.strip()) < 10:
                raise ApkError("כתוב תיאור קצת יותר מפורט (לפחות משפט).")
            icon = f.get_upload(uid, body.icon) if body.icon else None
            name = body.name.strip()
            if not 1 <= len(name) <= 30:
                raise ApkError("השם צריך להיות באורך 1 עד 30 תווים.")
        except (ApkError, SourceError) as e:
            fail(e)
        tid = f.start_task(uid, "create", lambda progress: f.create(
            uid, name, mode, url=url, files=files, description=body.description, icon=icon, slug=body.slug,
            private=body.private, progress=progress))
        return {"task": tid}

    @app.post("/api/apk/movies")
    async def apk_movies(request: Request, user: dict = Depends(apk_user)):
        """The bot's movies page as an Android app: created the first time, a new version after that."""
        f, uid = factory(request), user["id"]
        try:
            f.movies_url()
            f.gh(uid)
        except ApkError as e:
            fail(e)
        return {"task": f.start_task(uid, "movies", lambda progress: f.movies_app(uid, progress=progress))}

    @app.post("/api/apk/botapp/{kind}")
    async def apk_bot_app(kind: str, request: Request, user: dict = Depends(apk_user)):
        """One of the bot's own apps (movies, music, admin), each a separate Android app."""
        f, uid = factory(request), user["id"]
        if kind not in f.BOT_APPS or (kind == "admin" and not user["is_admin"]):
            raise HTTPException(404, "אין אפליקציה כזו")
        try:
            f.bot_app_url(kind)
            f.gh(uid)
        except ApkError as e:
            fail(e)
        return {"task": f.start_task(uid, kind, lambda progress: f.bot_app(uid, kind, progress=progress))}

    @app.get("/api/apk/tasks/{tid}")
    async def apk_task(tid: str, request: Request, user: dict = Depends(apk_user)):
        try:
            return factory(request).task(user["id"], tid)
        except ApkError as e:
            raise HTTPException(404, str(e))

    @app.get("/api/apk/apps/{app_id}")
    async def apk_detail(app_id: int, request: Request, user: dict = Depends(apk_user)):
        try:
            return await factory(request).detail(user["id"], app_id)
        except ApkError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/apk/apps/{app_id}/upgrade")
    async def apk_upgrade(app_id: int, body: UpgradeReq, request: Request, user: dict = Depends(apk_user)):
        f, uid = factory(request), user["id"]
        kw: dict = {}
        try:
            f.app(uid, app_id)
            if body.kind == "ai":
                if len(body.request.strip()) < 3:
                    raise ApkError("כתוב מה לשנות באפליקציה.")
                kw["request"] = body.request
            elif body.kind == "zip":
                kw["zip_bytes"] = f.get_upload(uid, body.upload)
                if not kw["zip_bytes"]:
                    raise ApkError("הקובץ לא הגיע לשרת. בחר אותו שוב.")
            elif body.kind == "url":
                kw["url"] = check_url(body.url)
            elif body.kind == "icon":
                kw["icon"] = f.get_upload(uid, body.icon)
                if not kw["icon"]:
                    raise ApkError("התמונה לא הגיעה לשרת. בחר אותה שוב.")
            elif body.kind not in ("rebuild", "java"):
                raise ApkError("סוג שדרוג לא מוכר.")
        except ApkError as e:
            fail(e)
        tid = f.start_task(uid, body.kind, lambda progress: f.upgrade(uid, app_id, body.kind, progress=progress, **kw))
        return {"task": tid}

    @app.post("/api/apk/builds/{build_id}/fix")
    async def apk_fix(build_id: int, request: Request, user: dict = Depends(apk_user)):
        f, uid = factory(request), user["id"]
        try:
            f.build(uid, build_id)
        except ApkError as e:
            fail(e)
        return {"task": f.start_task(uid, "fix", lambda progress: f.fix(uid, build_id, progress=progress))}

    @app.post("/api/apk/builds/{build_id}/retry")
    async def apk_retry(build_id: int, request: Request, user: dict = Depends(apk_user)):
        try:
            b = await factory(request).retry(user["id"], build_id)
        except (ApkError, GitHubError) as e:
            fail(e)
        return {"ok": True, "build_id": b["id"]}

    @app.post("/api/apk/builds/{build_id}/cancel")
    async def apk_cancel(build_id: int, request: Request, user: dict = Depends(apk_user)):
        try:
            await factory(request).cancel(user["id"], build_id)
        except ApkError as e:
            fail(e)
        return {"ok": True}

    @app.get("/api/apk/builds/{build_id}/log")
    async def apk_log(build_id: int, request: Request, user: dict = Depends(apk_user)):
        try:
            b = factory(request).build(user["id"], build_id)
        except ApkError as e:
            raise HTTPException(404, str(e))
        return {"error": b["error"], "log": b["log_tail"], "run_url": b["run_url"]}

    @app.post("/api/apk/builds/{build_id}/send")
    async def apk_send(build_id: int, request: Request, user: dict = Depends(apk_user)):
        f = factory(request)
        try:
            b = f.build(user["id"], build_id)
            if b["status"] != "ok":
                raise ApkError("לבנייה הזו אין קובץ APK.")
            await f.deliver(user["id"], build_id)
        except ApkError as e:
            fail(e)
        return {"ok": True}

    @app.get("/api/apk/builds/{build_id}/link")
    async def apk_link(build_id: int, request: Request, user: dict = Depends(apk_user)):
        try:
            return factory(request).dl_link(user["id"], build_id)
        except ApkError as e:
            fail(e)

    @app.get("/api/apk/dl/{build_id}")
    async def apk_download(build_id: int, request: Request, e: int = 0, t: str = ""):
        """No login header on a download link: the link itself is signed and expires after 15 minutes."""
        try:
            name, data = await factory(request).dl_bytes(build_id, e, t)
        except (ApkError, GitHubError) as err:
            raise HTTPException(403, getattr(err, "he", str(err)))
        from urllib.parse import quote
        return Response(data, media_type="application/vnd.android.package-archive",
                        headers={"Content-Disposition": f"attachment; filename=\"app.apk\"; filename*=UTF-8''{quote(name)}",
                                 "Cache-Control": "no-store"})

    @app.post("/api/apk/apps/{app_id}/key")
    async def apk_key(app_id: int, request: Request, user: dict = Depends(apk_user)):
        hub = hub_of(request)
        try:
            name, data, cap = hub.apk.signing_backup(user["id"], app_id)
        except ApkError as e:
            fail(e)
        await hub.tg.send_document_bytes(user["id"], name, data, cap)
        return {"ok": True}

    @app.delete("/api/apk/apps/{app_id}")
    async def apk_remove(app_id: int, request: Request, user: dict = Depends(apk_user)):
        try:
            return {"ok": True, "name": factory(request).remove(user["id"], app_id)}
        except ApkError as e:
            fail(e)

    @app.post("/api/apk/import")
    async def apk_import(request: Request, user: dict = Depends(apk_user)):
        try:
            return {"added": await factory(request).import_repos(user["id"])}
        except ApkError as e:
            fail(e)

    @app.get("/api/apk/apps/{app_id}/versions")
    async def apk_versions(app_id: int, request: Request, user: dict = Depends(apk_user)):
        try:
            return {"versions": await factory(request).versions(user["id"], app_id)}
        except ApkError as e:
            fail(e)

    @app.get("/api/apk/slug")
    async def apk_slug(request: Request, name: str = "", user: dict = Depends(apk_user)):
        f = factory(request)
        login = f.login(user["id"]) or "user"
        slug = naming.slugify(name)
        return {"slug": slug, "repo": naming.repo_name(slug), "package": naming.package_id(login, slug)}
