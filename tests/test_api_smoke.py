"""tests_api_smoke (wave 8): every GET endpoint without parameters answers without a server error, with all switches on."""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

SKIP = ("/api/admin/perf/deps", "/api/admin/dev/links", "/api/public/status", "/metrics", "/api/movies/thumb", "/api/img",
        "/api/admin/stores/health", "/api/music/stream", "/api/music/dl", "/api/admin/sec/vulns", "/api/admin/health",
        "/api/movies/resolve", "/api/music/peaks", "/api/ai/search-help")


class ApiSmoke(unittest.TestCase):
    def test_every_simple_get(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        hub = make_hub()
        hub.core.reg.set_many(sorted(features.LIVE), "on", 1, with_deps=True, force=True) if "force" in hub.core.reg.set_many.__code__.co_varnames \
            else hub.core.reg.set_many(sorted(features.LIVE), "on", 1, with_deps=True)
        hub.community.seen(1, {"first_name": "מנהל"})
        from app.main import create_app
        app = create_app(hub.s)
        app.state.hub = hub
        admin = {"id": 1, "is_admin": True}
        bad = []
        checked = 0
        for method, rx, fn in app.routes:
            path = rx.pattern.strip("^$")
            if method != "GET" or "(?P<" in path or path.startswith(SKIP) or not path.startswith("/api"):
                continue
            checked += 1
            try:
                st, _ = call(app, "GET", path, user=admin)
            except Exception as e:  # noqa: BLE001
                bad.append(f"{path}: {type(e).__name__}: {e}"[:200])
                continue
            if st >= 500:
                bad.append(f"{path}: {st}")
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.assertGreater(checked, 40)
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
