"""Wave 8 D over HTTP: /metrics, and the 🧪 developer tab of the panel."""
from __future__ import annotations

import hmac

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

from . import features
from .devtools import config_diff, validate_settings


def need(*keys: str) -> None:
    if not any(features.on(k) for k in keys):
        raise HTTPException(404, "התכונה כבויה כרגע")


def register(app, hub_of, current_user, admin_user) -> None:
    D = lambda r: hub_of(r).dev  # noqa: E731

    @app.get("/metrics")
    async def metrics(request: Request, token: str = ""):
        """metrics_endpoint: Prometheus text. ?token=… (shown in the panel) or the header Authorization: Bearer …"""
        need("metrics_endpoint")
        d = D(request)
        given = token or (request.headers.get("authorization") or "").replace("Bearer ", "").strip()
        if not given or not hmac.compare_digest(given, d.metrics_token()):
            raise HTTPException(403)
        return Response(d.metrics(), media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.get("/api/app/version")
    async def version(request: Request):
        """version_everywhere: one version for the bot, the panel and the apps."""
        from .version import APP_VERSION
        return {"version": APP_VERSION, "show": features.on("version_everywhere")}

    @app.get("/api/admin/dev")
    async def overview(request: Request, user: dict = Depends(admin_user)):
        d, hub = D(request), hub_of(request)
        keys = ("dry_run_updates", "auto_tests_on_update", "config_schema", "structured_logging", "metrics_endpoint", "plugin_examples",
                "docs_in_bot", "schema_migrate", "run_tests_panel", "debug_mode", "api_docs_page", "auto_changelog", "docs_link_check",
                "config_diff", "version_everywhere")
        on = {k: features.on(k) for k in keys}
        out = {"on": on, "info": d.info()}
        if on["config_schema"]:
            out["config"] = validate_settings(hub.s)
        if on["config_diff"]:
            out["diff"] = config_diff(hub.s, hub.core.reg)
        if on["metrics_endpoint"]:
            out["metrics_url"] = (hub.s.public_url or "") + "/metrics?token=" + d.metrics_token()
        if on["debug_mode"] and hub.is_owner(user["id"]):
            out["debug_token"] = d.debug_token()
        if on["run_tests_panel"]:
            out["tests"] = d.tests
        if on["schema_migrate"]:
            try:
                out["migrations"] = [dict(r) for r in hub.db.q("SELECT * FROM schema_migrations ORDER BY version")]
            except Exception:  # noqa: BLE001
                out["migrations"] = []
        if on["docs_in_bot"]:
            out["docs"] = d.docs()
        if on["plugin_examples"]:
            out["examples"] = [{"name": x["name"], "doc": x["doc"]} for x in d.examples()]
        return out

    @app.get("/api/admin/dev/routes")
    async def routes(request: Request, user: dict = Depends(admin_user)):
        need("api_docs_page")
        return {"items": D(request).routes(request.app)}

    @app.post("/api/admin/dev/tests")
    async def tests(request: Request, user: dict = Depends(admin_user)):
        need("run_tests_panel")
        return await D(request).run_tests()

    @app.get("/api/admin/dev/tests")
    async def tests_state(request: Request, user: dict = Depends(admin_user)):
        need("run_tests_panel")
        return D(request).tests

    @app.post("/api/admin/dev/debug-token")
    async def debug_token(request: Request, user: dict = Depends(admin_user)):
        need("debug_mode")
        if not hub_of(request).is_owner(user["id"]):
            raise HTTPException(403, "רק לבעלים של הבוט")
        return {"token": D(request).debug_token(new=True)}

    @app.get("/api/admin/dev/changelog")
    async def changelog(request: Request, n: int = 10, user: dict = Depends(admin_user)):
        need("auto_changelog")
        return Response(D(request).changelog(max(1, min(n, 50))).encode("utf-8"), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="CHANGELOG.md"'})

    @app.get("/api/admin/dev/links")
    async def links(request: Request, web: int = 0, user: dict = Depends(admin_user)):
        need("docs_link_check")
        d = D(request)
        items = d.link_check()
        if web:
            items = await d.check_web_links(items)
        return {"items": items, "broken": [x for x in items if x["ok"] is False]}

    @app.get("/api/admin/dev/example/{name}")
    async def example(name: str, request: Request, user: dict = Depends(admin_user)):
        need("plugin_examples")
        x = next((e for e in D(request).examples() if e["name"] == name), None)
        if not x:
            raise HTTPException(404)
        return Response(x["code"].encode("utf-8"), media_type="text/x-python; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.py"'})
