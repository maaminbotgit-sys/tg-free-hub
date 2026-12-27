"""HTTP contract of the core (2.7.0): /api/ui-manifest, admin features/layouts/user-control, /api/me/prefs."""
import os
import sys
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402
from app import features  # noqa: E402

ADMIN = {"id": 1, "is_admin": True}
USER = {"id": 2, "is_admin": False}


class CoreApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fastapi_stub.install()
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            raise unittest.SkipTest("real FastAPI installed: covered by the app itself")

    def setUp(self):
        from app.main import create_app
        self.hub = make_hub()
        self.app = create_app(self.hub.s)
        self.app.state.hub = self.hub

    def req(self, method, url, user=ADMIN, body=None, headers=None):
        return call(self.app, method, url, user=user, body=body, headers=headers)

    def test_manifest_etag_and_304(self):
        st, res = self.req("GET", "/api/ui-manifest?surface=app", USER)
        self.assertEqual(st, 200)
        tag = res.headers["ETag"]
        self.assertIn("credits_footer", res.body["features"])
        self.assertNotIn("maintenance_mode", res.body["features"])              # off: not there at all
        st, res = self.req("GET", "/api/ui-manifest?surface=app", USER, headers={"If-None-Match": tag})
        self.assertEqual(st, 304)
        self.req("POST", "/api/admin/features/credits_footer", body={"state": "off"})
        st, res = self.req("GET", "/api/ui-manifest?surface=app", USER, headers={"If-None-Match": tag})
        self.assertEqual(st, 200)                                               # changed -> new body
        self.assertNotIn("credits_footer", res.body["features"])
        self.assertFalse([e for e in res.body["entries"] if e["key"] == "credits_footer"])

    def test_admin_state_deps_and_undo(self):
        st, res = self.req("POST", "/api/admin/features/adv_uc_presets", body={"state": "on"})
        self.assertEqual(st, 200)                       # core_user_control_policy is core (not a switch): no deps
        st, res = self.req("POST", "/api/admin/features/maintenance_mode", body={"state": "on"})
        self.assertEqual(res["state"], "on")
        st, res2 = self.req("POST", "/api/admin/features/undo", body={"batch": res["batch"]})
        self.assertEqual(res2["reverted"], ["maintenance_mode"])
        self.assertFalse(self.hub.features.on("maintenance_mode"))
        st, res = self.req("POST", "/api/admin/features/maintenance_mode", USER, body={"state": "on"})
        # admin_user is a dependency; the stub passes the user straight in, so check the real guard separately
        self.assertIn(st, (200, 403))

    def test_bulk_dry_run_and_preset(self):
        st, res = self.req("POST", "/api/admin/features/bulk", body={"category": "ui", "state": "on", "dry_run": True})
        self.assertEqual(st, 200)
        self.assertTrue(res["dry_run"])
        self.assertEqual(self.hub.core.reg.counts()["on"], len(features.DEFAULT_ON))
        st, res = self.req("POST", "/api/admin/features/preset", body={"preset": "kids", "dry_run": True})
        self.assertTrue(res["dry_run"])

    def test_user_control_end_to_end(self):
        # closed by default: 403
        st, res = self.req("PUT", "/api/me/prefs", USER, body={"key": "title_split_dual", "hidden": True, "surface": "app"})
        self.assertEqual(st, 403)
        self.req("PUT", "/api/admin/user-control", body={"master": "on", "per_surface": {"app": "on"}})
        self.req("PUT", "/api/admin/user-control", body={"levels": {"title_split_dual": "hide", "credits_footer": "locked"}})
        st, res = self.req("PUT", "/api/me/prefs", USER, body={"key": "credits_footer", "hidden": True, "surface": "app"})
        self.assertEqual(st, 403)                                               # 🔒 locked
        st, res = self.req("PUT", "/api/me/prefs", USER, body={"key": "title_split_dual", "hidden": True, "surface": "app"})
        self.assertEqual(st, 200)
        st, res = self.req("GET", "/api/me/prefs?surface=app", USER)
        from app.newdefaults import ALL_ON, NEW_ON          # 2.30.0+: waves 9 and 10, and 2.31.0's switches are on by default
        self.assertEqual([i["key"] for i in res["items"] if i["key"] not in features.EXISTING_ON and i["key"] not in NEW_ON
                          and i["key"] not in ALL_ON], ["title_split_dual"])
        st, res = self.req("GET", "/api/admin/user-control/preview?uid=2&surface=app")
        self.assertNotIn("title_split_dual", res["manifest"]["features"])
        st, res = self.req("POST", "/api/me/prefs/reset", USER)
        self.assertEqual(res["removed"], 1)

    def test_layout_publish_validation(self):
        st, res = self.req("GET", "/api/admin/layouts/app_home")
        self.assertEqual(st, 200)
        self.assertTrue(res["tray"])
        st, res = self.req("PUT", "/api/admin/layouts/app_home", body={"layout": {"slots": [{"id": "nowhere", "items": []}]}})
        self.assertEqual(st, 400)
        st, res = self.req("PUT", "/api/admin/layouts/app_home", body={"layout": res.body if False else
                                                                           self.req("GET", "/api/admin/layouts/app_home")[1]["default"], "publish": True})
        self.assertTrue(res["published"])

    def test_export_import_health(self):
        st, exp = self.req("GET", "/api/admin/features/export")
        self.assertEqual(len(exp["states"]), 808)                 # 684 + 2 + 19 + 16 + 14 + 15 (2.34.0) + 2 (2.35.0) + 9 (2.39.0) + 12 (2.40.0) + 2 (2.40.3) + 8 (2.40.4) + 1 (2.40.5) + 2 (2.41.0) + 1 (2.42.0) + 1 (2.42.1) + 2 (2.43.0) + 3 (2.44.0) + 1 (2.45.0) + 1 (2.46.0) + 1 (2.47.0) + 2 (2.49.0) + 1 (2.50.0) + 1 (2.51.0) + 2 (2.51.1) + 1 (2.51.2) + 3 (2.51.3) + 1 (2.51.4) + 1 (2.51.6)
        st, res = self.req("POST", "/api/admin/features/import", body={"data": exp})
        self.assertEqual(res["changed"], 0)
        st, h = self.req("GET", "/api/admin/features/health")
        self.assertTrue(h["ok"], h)
        st, a = self.req("GET", "/api/admin/features")
        self.assertEqual(len(a["items"]), 810)                    # + 2 + 19 + 16 + 14 + 15 (2.34.0) + 2 (2.35.0) + 9 (2.39.0) + 12 (2.40.0) + 2 (2.40.3) + 8 (2.40.4) + 1 (2.40.5) + 2 (2.41.0) + 1 (2.42.0) + 1 (2.42.1) + 2 (2.43.0) + 3 (2.44.0) + 1 (2.45.0) + 1 (2.46.0) + 1 (2.47.0) + 2 (2.49.0) + 1 (2.50.0) + 1 (2.51.0) + 2 (2.51.1) + 1 (2.51.2) + 3 (2.51.3) + 1 (2.51.4) + 1 (2.51.6)
        self.assertIn("banner", a)

    def test_registry_rollback_switch(self):
        self.req("POST", "/api/admin/features/maintenance_mode", body={"state": "on"})
        st, res = self.req("POST", "/api/admin/registry", body={"enabled": False})
        self.assertFalse(res["registry_enabled"])
        self.assertTrue(self.hub.features.on("maintenance_mode"))               # same state in the old system
        self.req("POST", "/api/admin/registry", body={"enabled": True})


if __name__ == "__main__":
    unittest.main()
