"""Wave 8 B over HTTP: cached pictures in a few sizes, the server's status, dependency check, maintenance buttons."""
from __future__ import annotations

import asyncio
import hmac
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

from . import features


class FeatureGZip:
    """gzip_responses: Starlette's GZip, active only while the switch is on (big JSON answers shrink by ~80%)."""

    def __init__(self, app):
        from starlette.middleware.gzip import GZipMiddleware
        self.app = app
        self.gz = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and features.on("gzip_responses") \
                and not scope.get("path", "").startswith(("/api/stream/", "/api/movies/index")):   # Range bytes / already gzip
            return await self.gz(scope, receive, send)
        return await self.app(scope, receive, send)


class PerfASGI:
    """latency_metrics + api_response_cache as plain ASGI (no buffering of other answers, safe with streaming and disconnects)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        app = scope.get("app")
        hub = getattr(getattr(app, "state", None), "hub", None)
        perf = getattr(hub, "perf", None)
        if perf is None:
            return await self.app(scope, receive, send)
        t0 = time.perf_counter()
        method, path = scope.get("method", "GET"), scope.get("path", "")
        if method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/"):
            perf.cache.clear()                                  # any change: the short cache starts over
        key = None
        if perf.cacheable(method, path):
            hd = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
            key = perf.cache.key(path, (scope.get("query_string") or b"").decode("latin-1"),
                                 hd.get("authorization", "") + hd.get("x-init-data", "") + "|" + hd.get("x-profile", "") + "|" + hd.get("x-view-as", ""))
            hit = perf.cache.get(key)
            if hit:
                status, body, ctype = hit
                await send({"type": "http.response.start", "status": status,
                            "headers": [(b"content-type", (ctype or "application/json").encode("latin-1")), (b"content-length", str(len(body)).encode()),
                                        (b"x-cache", b"hit")]})
                await send({"type": "http.response.body", "body": body})
                perf.record_latency(path, (time.perf_counter() - t0) * 1000)
                return
        state = {"status": 0, "ctype": "", "chunks": []}

        async def wrapped(msg):
            if msg["type"] == "http.response.start":
                state["status"] = msg.get("status", 0)
                for k, v in msg.get("headers") or []:
                    if k.lower() == b"content-type":
                        state["ctype"] = v.decode("latin-1")
            elif msg["type"] == "http.response.body":
                if key is not None and state["status"] == 200:
                    state["chunks"].append(msg.get("body", b""))
                if not msg.get("more_body"):
                    perf.record_latency(path, (time.perf_counter() - t0) * 1000)
                    if key is not None and state["status"] == 200:
                        perf.cache.put(key, 200, b"".join(state["chunks"]), state["ctype"])
            await send(msg)
        await self.app(scope, receive, wrapped)


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, current_user, admin_user) -> None:
    P = lambda r: hub_of(r).perf  # noqa: E731

    @app.get("/api/img/{mid}/{kind}")
    async def image(mid: int, kind: str, request: Request, t: str = "", w: int = 342):
        """thumb_cache_disk + responsive_images + webp_images. A signed URL (an <img> has no sign-in header)."""
        need("thumb_cache_disk")
        p = P(request)
        if kind not in ("p", "b") or not t or not hmac.compare_digest(t, p.sig(mid, kind)):
            raise HTTPException(403)
        webp = "image/webp" in (request.headers.get("accept") or "")
        got = await p.image(mid, kind, w if features.on("responsive_images") else (342 if kind == "p" else 780), webp)
        if not got:
            raise HTTPException(404)
        return Response(got[0], media_type=got[1], headers={"Cache-Control": "public, max-age=2592000", "Vary": "Accept"})

    @app.get("/api/admin/perf")
    async def status(request: Request, user: dict = Depends(admin_user)):
        keys = ("sqlite_wal", "index_review", "slow_query_log", "fts_incremental", "api_response_cache", "gzip_responses", "latency_metrics",
                "thumb_cache_disk", "responsive_images", "webp_images", "home_progressive", "telegram_flood_guard", "tg_send_queue",
                "webhook_dedupe", "job_retry", "memory_guard", "disk_guard", "concurrency_limit", "worker_split", "lite_mode_server",
                "startup_stagger", "graceful_shutdown", "startup_selfcheck", "auto_source_fallback", "dead_file_check", "sampled_file_check",
                "smart_prefetch", "tmp_cleanup_often", "cache_prune", "backup_compress", "request_timeouts", "deps_check")
        return {"on": {k: features.on(k) for k in keys}, **P(request).status()}

    @app.get("/api/admin/perf/deps")
    async def deps(request: Request, user: dict = Depends(admin_user)):
        need("deps_check")
        return await P(request).deps()

    @app.post("/api/admin/perf/prune")
    async def prune(request: Request, user: dict = Depends(admin_user)):
        need("cache_prune")
        return await asyncio.to_thread(P(request).prune)

    @app.post("/api/admin/perf/check-files")
    async def check_files(request: Request, user: dict = Depends(admin_user)):
        need("dead_file_check", "sampled_file_check")
        try:
            return await P(request).check_sources(50)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"הבדיקה נכשלה: {e}")

    @app.post("/api/admin/perf/cache/clear")
    async def cache_clear(request: Request, user: dict = Depends(admin_user)):
        need("api_response_cache")
        P(request).cache.clear()
        return {"ok": True}

    @app.post("/api/admin/perf/tune")
    async def tune(request: Request, user: dict = Depends(admin_user)):
        need("sqlite_wal", "index_review", "fts_incremental")
        return {"done": await asyncio.to_thread(P(request).tune_db)}
