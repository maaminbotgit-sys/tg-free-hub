"""Wave 6 A over HTTP: the personal area (web/me.html), public status / download / changelog, the admin's community tab."""
from __future__ import annotations

import os
import re
import time

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from . import features
from .version import APP_VERSION

START = time.time()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FeedbackReq(BaseModel):
    text: str
    kind: str = "idea"
    anon: bool = False


class OnReq(BaseModel):
    on: bool = True


class ListReq(BaseModel):
    title: str = ""
    ids: list[int] = []
    from_mylist: bool = False


class MovieReq(BaseModel):
    movie_id: int


class StatusReq(BaseModel):
    status: str


class PollReq(BaseModel):
    question: str
    options: list[str]


class SettingsReq(BaseModel):
    news_channel: str = ""


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def latest_changes(path: str | None = None) -> dict:
    """changelog_in_app: the newest section of CHANGELOG_HE.md -> {"version", "lines"}."""
    try:
        txt = open(path or os.path.join(ROOT, "CHANGELOG_HE.md"), encoding="utf-8").read()
    except OSError:
        return {"version": APP_VERSION, "lines": []}
    m = re.search(r"^## (\S+)\s*$(.*?)(?=^## |\Z)", txt, re.M | re.S)
    if not m:
        return {"version": APP_VERSION, "lines": []}
    lines = [ln.rstrip() for ln in m.group(2).strip().splitlines() if ln.strip() and not ln.startswith("<")]
    return {"version": m.group(1), "lines": lines[:40]}


def register(app, hub_of, current_user, admin_user) -> None:
    C = lambda request: hub_of(request).community  # noqa: E731

    # ------------------------------------------------------------ public (no sign-in)
    @app.get("/api/public/status")
    async def public_status(request: Request):
        need("public_status_page")
        hub = hub_of(request)
        bot_ok = bool(await hub.bot_username())
        try:
            titles = hub.movies.stats()["titles"]
        except Exception:  # noqa: BLE001
            titles = 0
        songs = hub.db.one("SELECT COUNT(*) c FROM music_tracks WHERE status='ready'")["c"]
        return {"ok": True, "bot": bot_ok, "version": APP_VERSION, "uptime": int(time.time() - START),
                "titles": titles, "songs": songs, "maintenance": features.on("maintenance_mode"), "ts": int(time.time())}

    @app.get("/api/public/changelog")
    async def public_changelog(request: Request):
        if features.on("release_notes_admin"):            # wave 7 C: the admin's own "מה חדש" wins
            note = hub_of(request).more.latest_note()
            if note:
                return note
        need("changelog_in_app")
        return latest_changes()

    @app.get("/api/public/apps")
    async def public_apps(request: Request):
        need("download_page")
        hub = hub_of(request)
        rows = hub.db.q("SELECT a.id, a.name, a.version, a.color, a.icon, (SELECT b.apk_url FROM apk_builds b WHERE b.app_id=a.id AND "
                        "b.status='ok' AND b.apk_url!='' ORDER BY b.id DESC LIMIT 1) url, (SELECT b.size FROM apk_builds b WHERE b.app_id=a.id "
                        "AND b.status='ok' ORDER BY b.id DESC LIMIT 1) size FROM apk_apps a WHERE a.private=0 AND a.status='ok' ORDER BY a.id")
        apps = [dict(r) for r in rows if r["url"]]
        base = (hub.s.public_url or "").rstrip("/")
        bot = await hub.bot_username()
        web = [x for x in ([{"name": "הבוט בטלגרם", "url": f"https://t.me/{bot}"}] if bot else [])
               + ([{"name": "סרטים", "url": base + "/movies.html"}, {"name": "מוזיקה", "url": base + "/music.html"}] if base else [])]
        return {"apps": apps, "web": web}

    # ------------------------------------------------------------ the personal area
    @app.get("/api/community/me")
    async def me(request: Request, user: dict = Depends(current_user)):
        cm = C(request)
        out = cm.profile(user["id"])
        out["name"] = cm.display(user["id"])
        if features.on("invite_links") or features.on("share_bot_button"):
            out["invite"] = await cm.invite_link(user["id"])
        if features.on("public_lists"):
            out["lists"] = cm.my_public_lists(user["id"])
        return out

    @app.post("/api/community/feedback")
    async def feedback(body: FeedbackReq, request: Request, user: dict = Depends(current_user)):
        hub = hub_of(request)
        try:
            fid = C(request).add_feedback(user["id"], body.text, body.kind, body.anon)
        except ValueError as e:
            raise HTTPException(400, str(e))
        head = "🕶 משוב אנונימי" if body.anon else f"💬 משוב מ{C(request).display(user['id'])}"
        await hub.notify_admins(f"{head} (#{fid}):\n{' '.join(body.text.split())[:800]}")
        return {"ok": True, "id": fid}

    @app.get("/api/community/requests")
    async def requests_(request: Request, user: dict = Depends(current_user)):
        need("community_requests_vote")
        return {"items": C(request).open_requests(user["id"])}

    @app.post("/api/community/requests/{rid}/vote")
    async def vote(rid: int, body: OnReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"votes": C(request).vote_request(user["id"], rid, body.on) + 1}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/community/lists")
    async def list_new(body: ListReq, request: Request, user: dict = Depends(current_user)):
        ids = list(body.ids)
        if body.from_mylist and not ids:                 # "❤️ הרשימה שלי" (wave 4) as a list anyone with the link can see
            ids = [r["movie_id"] for r in hub_of(request).db.q("SELECT movie_id FROM user_marks WHERE user_id=? AND kind='list' "
                                                               "ORDER BY ts DESC LIMIT 100", (user["id"],))]
        try:
            tok = C(request).make_public_list(user["id"], body.title, ids)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"token": tok}

    @app.get("/api/community/lists/{token}")
    async def list_get(token: str, request: Request, user: dict = Depends(current_user)):
        need("public_lists")
        try:
            return C(request).public_list(token)
        except ValueError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/community/watch")
    async def watch(body: MovieReq, request: Request, user: dict = Depends(current_user)):
        try:
            tok = C(request).watch_invite(user["id"], body.movie_id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        bot = await hub_of(request).bot_username()
        return {"token": tok, "link": f"https://t.me/{bot}?start=wt_{tok}" if bot else ""}

    @app.post("/api/community/quote")
    async def quote(body: OnReq, request: Request, user: dict = Depends(current_user)):
        need("quote_of_day")
        C(request).quote_sub(user["id"], body.on)
        q, film = C(request).quote_today()
        return {"on": body.on, "quote": q, "film": film}

    # ------------------------------------------------------------ the admin's community tab
    @app.get("/api/admin/community")
    async def admin_c(request: Request, user: dict = Depends(admin_user)):
        cm = C(request)
        on = {k: features.on(k) for k in ("invite_links", "feedback_form", "anonymous_feedback", "polls", "telegram_channel_news",
                                          "leaderboard_inviters", "notify_digest_mode", "quiet_hours", "community_requests_vote")}
        out = {"on": on, "overview": cm.admin_overview()}
        if on["invite_links"]:
            out["referrals"] = cm.referrals(100)
        if on["leaderboard_inviters"]:
            out["leaderboard"] = cm.leaderboard()
        if on["feedback_form"] or on["anonymous_feedback"]:
            out["feedback"] = cm.feedback_list()[:100]
        if on["polls"]:
            out["polls"] = cm.poll_results()
        if on["telegram_channel_news"]:
            out["news_channel"] = hub_of(request).db.meta_get("cm:news_channel", "")
        if on["community_requests_vote"]:
            out["requests"] = cm.open_requests(0)[:30]
        return out

    @app.post("/api/admin/community/feedback/{fid}")
    async def admin_fb(fid: int, body: StatusReq, request: Request, user: dict = Depends(admin_user)):
        try:
            C(request).feedback_set(fid, body.status)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/admin/community/polls")
    async def admin_poll(body: PollReq, request: Request, user: dict = Depends(admin_user)):
        try:
            pid = C(request).poll_create(body.question, body.options)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"id": pid}

    @app.post("/api/admin/community/polls/{pid}/send")
    async def admin_poll_send(pid: int, request: Request, user: dict = Depends(admin_user)):
        need("polls")
        try:
            return {"sent": await C(request).poll_send(pid)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/admin/community/settings")
    async def admin_settings(body: SettingsReq, request: Request, user: dict = Depends(admin_user)):
        ch = body.news_channel.strip()
        if ch and not re.fullmatch(r"-?\d{5,20}|@[A-Za-z0-9_]{4,40}", ch):
            raise HTTPException(400, "מזהה ערוץ לא תקין (מספר או @שם)")
        hub_of(request).db.meta_set("cm:news_channel", ch)
        return {"ok": True}

    @app.post("/api/admin/community/flush")
    async def admin_flush(request: Request, user: dict = Depends(admin_user)):
        return {"sent": await C(request).flush_admin(force=True)}
