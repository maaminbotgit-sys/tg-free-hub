"""Wave 8 C over HTTP: middleware (headers, scraping, limits, hidden errors, CORS by switch) and the security routes."""
from __future__ import annotations

import json
import logging
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from . import features
from .sec import REPORT_REASONS, new_error_id

log = logging.getLogger("hub.sec")
BIG_PATHS = ("/api/admin/restore", "/api/apk", "/api/admin/settings/import", "/api/ai/voice", "/api/search/poster", "/api/movies/poster")


def _json(send_status: int, detail: str) -> tuple[dict, dict]:
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
    return ({"type": "http.response.start", "status": send_status,
             "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode())]},
            {"type": "http.response.body", "body": body})


class SecurityASGI:
    """security_headers, anti_scrape, rate_limit_api, input_validation (body size) and hide_stack_traces, as plain ASGI."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        app = scope.get("app")
        hub = getattr(getattr(app, "state", None), "hub", None)
        sec = getattr(hub, "sec", None)
        if sec is None:
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        hd = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        ip = (hd.get("x-forwarded-for") or hd.get("cf-connecting-ip") or "").split(",")[0].strip() or (scope.get("client") or ["", 0])[0]
        if path.startswith("/api/"):
            if features.on("anti_scrape") and ip and not path.startswith("/api/stream/"):   # 2.33: a player seeks a lot                 # one address, hundreds of requests a minute: a 5 minute pause
                if not sec.ip.hit("ip:" + ip, int(features.cfg("anti_scrape", "per_min", 300) or 300), 60, 300):
                    for m in _json(429, "יותר מדי בקשות מהכתובת הזו. נסו שוב בעוד כמה דקות."):
                        await send(m)
                    return
            if features.on("rate_limit_api") and scope.get("method") != "GET" and not path.startswith("/api/public/"):
                who = hd.get("authorization", "")[-24:] or hd.get("x-init-data", "")[-40:] or ip
                if who and not sec.api.hit("w:" + who, int(features.cfg("rate_limit_api", "per_min", 60) or 60), 60, 60):
                    for m in _json(429, "יותר מדי פעולות בדקה. נסו שוב עוד רגע."):
                        await send(m)
                    return
            if features.on("input_validation"):
                try:
                    size = int(hd.get("content-length") or 0)
                except ValueError:
                    size = 0
                limit = 80 * 2**20 if path.startswith(BIG_PATHS) else 2 * 2**20
                if size > limit:
                    for m in _json(413, "הבקשה גדולה מדי."):
                        await send(m)
                    return
        headers_on = features.on("security_headers")
        hide = features.on("hide_stack_traces")
        started = {"v": False}

        async def wrapped(msg):
            if msg["type"] == "http.response.start":
                started["v"] = True
                if headers_on:
                    h = list(msg.get("headers") or [])
                    have = {k.lower() for k, _ in h}
                    add = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"strict-origin-when-cross-origin"),
                           (b"permissions-policy", b"geolocation=(), camera=(self), microphone=(self)"),
                           (b"content-security-policy", b"frame-ancestors 'self' https://web.telegram.org https://*.telegram.org; "
                                                        b"object-src 'none'; base-uri 'self'")]
                    if (hd.get("x-forwarded-proto") or scope.get("scheme")) == "https":
                        add.append((b"strict-transport-security", b"max-age=31536000"))
                    h += [x for x in add if x[0] not in have]
                    msg = dict(msg, headers=h)
            await send(msg)
        try:
            await self.app(scope, receive, wrapped)
        except Exception as e:  # noqa: BLE001
            if not hide or started["v"]:
                raise
            eid = new_error_id()                          # the user sees a short code; the details stay in the log
            log.exception("error %s on %s", eid, path)
            try:
                await hub.monitor.report(e, f"HTTP {path} ({eid})")
            except Exception:  # noqa: BLE001
                pass
            dev = getattr(hub, "dev", None)               # debug_mode: the owner's debug header gets the details
            extra = ("\n" + dev.error_details(e)) if dev is not None and dev.debug_ok(hd.get("x-debug")) else ""
            for m in _json(500, f"שגיאה פנימית. קוד לבירור: {eid}" + extra):
                await send(m)


class FeatureCORS:
    """cors_tighten: CORS only for the bot's own public address while the switch is on (instead of every site)."""

    def __init__(self, app, wide=None, public_url: str = ""):
        from starlette.middleware.cors import CORSMiddleware
        self.app = app
        self.wide = CORSMiddleware(app, allow_origins=wide or ["*"], allow_methods=["*"], allow_headers=["*"], allow_credentials=False)
        origins = [public_url.rstrip("/")] if public_url else []
        import os
        extra = [o.strip() for o in os.environ.get("CORS_EXTRA", "").split(",") if o.strip()]
        self.tight = CORSMiddleware(app, allow_origins=origins + extra + ["https://web.telegram.org", "https://localhost", "http://localhost",
                                                                         "capacitor://localhost"], allow_methods=["*"], allow_headers=["*"],
                                    allow_credentials=False)

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and (features.on("cors_tighten") or features.on("bug_cors_wildcard")):
            return await self.tight(scope, receive, send)
        return await self.wide(scope, receive, send)


class ReportReq(BaseModel):
    kind: str
    ref: int
    reason: str
    note: str = ""


class TakedownReq(BaseModel):
    name: str
    email: str
    work: str
    target: str = ""
    claim: str


class DecideReq(BaseModel):
    accept: bool
    note: str = ""


class ListReq(BaseModel):
    value: str = ""


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, current_user, admin_user) -> None:
    S = lambda r: hub_of(r).sec  # noqa: E731

    def bad(e):
        raise HTTPException(400, str(e))

    # ------------------------------------------------------------ users
    @app.get("/api/me/sec")
    async def me_sec(request: Request, user: dict = Depends(current_user)):
        s = S(request)
        return {"consent_needed": s.needs_consent(user["id"]), "reasons": REPORT_REASONS if features.on("content_report") else {},
                "on": {k: features.on(k) for k in ("content_report", "privacy_forget_me", "data_export_user", "terms_privacy_pages", "age_gate")}}

    @app.post("/api/me/consent")
    async def consent(request: Request, user: dict = Depends(current_user)):
        need("terms_privacy_pages")
        S(request).consent(user["id"])
        return {"ok": True}

    @app.post("/api/me/age-confirm")
    async def age_confirm(request: Request, user: dict = Depends(current_user)):
        need("age_gate")
        S(request).age_confirm(user["id"])
        return {"ok": True}

    @app.post("/api/report")
    async def report(body: ReportReq, request: Request, user: dict = Depends(current_user)):
        try:
            return {"id": S(request).report(user["id"], body.kind, body.ref, body.reason, body.note)}
        except ValueError as e:
            bad(e)

    @app.get("/api/me/data")
    async def my_data(request: Request, user: dict = Depends(current_user)):
        need("data_export_user")
        data = json.dumps(S(request).export(user["id"]), ensure_ascii=False, indent=1, default=str).encode("utf-8")
        return Response(content=data, media_type="application/json", headers={"Content-Disposition": 'attachment; filename="my-data.json"'})

    @app.post("/api/me/forget")
    async def forget(request: Request, user: dict = Depends(current_user)):
        need("privacy_forget_me")
        hub = hub_of(request)
        from . import conversations
        conversations.forget(hub.db, user["id"])
        hub.reset_history(user["id"])
        return {"deleted": S(request).forget(user["id"])}

    @app.post("/api/public/takedown")
    async def takedown(body: TakedownReq, request: Request):
        need("takedown_requests")
        s = S(request)
        ip = s.client_ip(request) or "?"
        if not s.ip.hit("td:" + ip, 3, 3600, 3600):
            raise HTTPException(429, "נשלחו כבר כמה בקשות מהכתובת הזו. נסו שוב מאוחר יותר.")
        try:
            return s.takedown(body.name, body.email, body.work, body.target, body.claim)
        except ValueError as e:
            bad(e)

    # ------------------------------------------------------------ the admin
    @app.get("/api/admin/sec")
    async def admin_sec(request: Request, user: dict = Depends(admin_user)):
        s, hub = S(request), hub_of(request)
        keys = ("rate_limit_api", "secret_scan_logs", "admin_2step", "session_expiry", "ip_throttle_login", "cors_tighten", "upload_zip_scan",
                "env_secrets_audit", "privacy_forget_me", "data_export_user", "admin_action_confirm", "safe_downloads", "block_executables",
                "token_rotation", "hide_user_ids", "audit_download_urls", "age_gate", "content_report", "two_admin_approval", "takedown_requests",
                "terms_privacy_pages", "signed_urls", "anti_scrape", "dup_account_guard", "security_headers", "input_validation", "csrf_admin",
                "suspicious_login", "encrypt_secrets_db", "admin_allowlist", "dep_vuln_scan", "hide_stack_traces", "sanitize_free_text")
        on = {k: features.on(k) for k in keys}
        out = {"on": on}
        if on["content_report"]:
            out["reports"] = s.reports()
        if on["takedown_requests"]:
            out["takedowns"] = s.takedowns()
        if on["audit_download_urls"]:
            out["dl_log"] = s.dl_log(limit=60)
        if on["env_secrets_audit"] or on["encrypt_secrets_db"]:
            out["audit"] = s.secrets_audit()
        if on["admin_allowlist"]:
            out["allowlist"] = hub.db.meta_get("sec:admin_allow", "")
        if on["token_rotation"]:
            out["rotated_at"] = float(hub.db.meta_get("sec:rotated_at", "0") or 0)
        return out

    @app.post("/api/admin/sec/report/{rid}/{action}")
    async def report_decide(rid: int, action: str, request: Request, user: dict = Depends(admin_user)):
        try:
            S(request).resolve_report(rid, "hide" if action == "hide" else "dismiss", user["id"])
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/sec/takedown/{tid}")
    async def takedown_decide(tid: int, body: DecideReq, request: Request, user: dict = Depends(admin_user)):
        try:
            S(request).decide_takedown(tid, body.accept, body.note, user["id"])
        except ValueError as e:
            bad(e)
        return {"ok": True}

    @app.post("/api/admin/sec/rotate")
    async def rotate(request: Request, user: dict = Depends(admin_user)):
        need("token_rotation")
        if not hub_of(request).is_owner(user["id"]):
            raise HTTPException(403, "רק לבעלים של הבוט")
        ts = S(request).rotate(user["id"])
        await hub_of(request).notify_admins("🔑 מפתחות הכניסה הוחלפו: כל המכשירים שמחוברים לאפליקציה נותקו (טלגרם לא מושפע).")
        return {"rotated_at": ts}

    @app.post("/api/admin/sec/allowlist")
    async def allowlist(body: ListReq, request: Request, user: dict = Depends(admin_user)):
        need("admin_allowlist")
        if not hub_of(request).is_owner(user["id"]):
            raise HTTPException(403, "רק לבעלים של הבוט")
        import re
        ids = sorted({int(x) for x in re.findall(r"\d{4,}", body.value)})
        hub_of(request).db.meta_set("sec:admin_allow", ",".join(map(str, ids)))
        return {"ids": ids}

    @app.get("/api/admin/sec/dl-log")
    async def dl_log(request: Request, q: str = "", user: dict = Depends(admin_user)):
        need("audit_download_urls")
        return {"items": S(request).dl_log(q[:100])}

    @app.post("/api/admin/sec/vulns")
    async def vulns(request: Request, user: dict = Depends(admin_user)):
        need("dep_vuln_scan")
        return await S(request).vuln_scan()


__all__ = ["SecurityASGI", "FeatureCORS", "register", "time"]
