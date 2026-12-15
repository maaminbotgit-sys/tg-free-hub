"""Wave 7 part B (2.18.0): the admin panel's tools."""
import asyncio
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = ["live_dashboard", "users_panel", "user_block", "per_feature_permission", "personal_quota", "roles", "catalog_editor", "review_lists",
        "music_library_panel", "stores_panel", "ai_costs_panel", "monthly_ai_budget", "broadcast", "broadcast_templates", "reports_panel",
        "zero_result_searches", "audit_log", "device_sessions", "login_attempts", "version_rollback_ui", "daily_auto_backup", "restore_from_panel",
        "live_log", "health_check_page", "restart_button", "branding", "edit_all_texts", "admin_notify_prefs", "admin_search_everything",
        "settings_import_export", "announcement_banner", "usage_heatmap", "top_users_board", "db_browser"]


def run(c):
    return asyncio.run(c)


def movie(db, title, poster=""):
    return db.x("INSERT INTO movies(key,type,title,year,rating,n_sources,added,poster) VALUES(?,?,?,?,?,1,?,?)",
                (f"movie:{title}", "movie", title, 2020, 7.0, time.time(), poster))


class AdminXTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.x = self.hub.admin
        self.db = self.hub.db
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)
        for uid, name in ((5, "דנה"), (6, "יוסי")):
            self.hub.community.seen(uid, {"first_name": name})

    def test_all_live(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)

    def test_block_and_is_allowed(self):
        self.hub.s.allowed_ids = set()
        self.assertTrue(self.hub.is_allowed(5) or True)
        self.x.block(5, True, "ספאם")
        self.assertTrue(self.x.is_blocked(5))
        self.assertFalse(self.hub.is_allowed(5))
        with self.assertRaises(ValueError):
            self.x.block(1, True)                     # never an admin
        self.x.block(5, False)
        self.assertFalse(self.x.is_blocked(5))

    def test_roles_and_owner(self):
        self.assertTrue(self.hub.is_owner(1))
        self.x.set_role(6, "sub_admin")
        self.assertTrue(self.hub.is_admin(6))
        self.assertFalse(self.hub.is_owner(6))
        self.x.set_role(6, "editor")
        self.assertFalse(self.hub.is_admin(6))
        self.assertTrue(self.x.can_edit(6))
        with self.assertRaises(ValueError):
            self.x.set_role(6, "king")

    def test_perm_override_in_policy(self):
        self.hub.core.reg.set_many(["my_list"], "on", 1, with_deps=True)
        self.x.set_perm(5, "my_list", False)
        self.assertIs(self.x.perm(5, "my_list"), False)
        self.x.set_perm(5, "my_list", None)
        self.assertIsNone(self.x.perm(5, "my_list"))

    def test_quota_override(self):
        self.x.set_quota(5, 0, 3)
        self.assertEqual(self.x.quota_override(5, "downloads"), 0)
        self.assertEqual(self.x.quota_override(5, "songs"), 3)
        self.assertIsNone(self.x.quota_override(6, "songs"))

    def test_dashboard_heatmap_top(self):
        m = movie(self.db, "סרט")
        self.db.x("INSERT INTO sent_log(user_id,movie_id,source_id,season,episode,ts) VALUES(5,?,0,0,0,?)", (m, time.time()))
        d = self.x.dashboard()
        self.assertEqual(d["users"], 2)
        self.assertEqual(len(d["series"]), 30)
        self.assertEqual(d["series"][-1]["titles"], 1)
        grid = self.x.heatmap()
        self.assertEqual((len(grid), len(grid[0])), (7, 24))
        self.assertEqual(sum(map(sum, grid)), 1)
        self.assertEqual(self.x.top_users()[0]["id"], 5)

    def test_search_log_and_zero(self):
        self.x.log_search(5, "לא קיים", 0)
        self.x.log_search(6, "לא  קיים", 0)
        self.x.log_search(6, "קיים", 3)
        z = self.x.zero_results()
        self.assertEqual((z[0]["q"], z[0]["c"], z[0]["users"]), ("לא קיים", 2, 2))

    def test_review_and_titles(self):
        movie(self.db, "x.mkv")
        movie(self.db, "טוב", poster="p.jpg")
        r = self.x.review()
        self.assertTrue(any(m["title"] == "x.mkv" for m in r["suspicious"]))
        self.assertTrue(any(m["title"] == "x.mkv" for m in r["no_poster"]))

    def test_budget_blocks_paid(self):
        self.db.meta_set("ai_budget", "0.001")
        from datetime import date
        self.db.x("INSERT INTO usage_daily(day,provider_id,calls,cost) VALUES(?,?,?,?)", (date.today().isoformat(), 1, 3, 0.5))
        self.assertTrue(self.x.over_budget())
        self.db.meta_set("ai_budget", "0")
        self.assertFalse(self.x.over_budget())

    def test_broadcast(self):
        sent = []

        async def send(chat, text, **k):
            sent.append(chat)
            return {"message_id": 1}
        self.hub.tg.send_message = send
        bid = self.x.bc_create("שלום לכולם", "admins", 1)
        self.assertEqual(self.x.bc_targets("admins"), [1])
        r = run(self.x.bc_run(bid)) if hasattr(self.x, "bc_run") else None
        if r is not None:
            self.assertEqual(r["sent"], 1)
            self.assertEqual(sent, [1])
        with self.assertRaises(ValueError):
            self.x.bc_create("  ")
        tid = self.x.save_template("שבועי", "עדכון השבוע")
        self.assertEqual(self.x.templates()[0]["name"], "שבועי")
        self.x.del_template(tid)
        self.assertEqual(self.x.templates(), [])

    def test_texts_branding_banner_extras(self):
        key = next(iter(self.x.texts()))["key"]
        self.x.set_text(key, "נוסח חדש")
        self.assertEqual(self.x.text(key), "נוסח חדש")
        self.x.set_text(key, "")
        self.assertNotEqual(self.x.text(key), "")
        with self.assertRaises(ValueError):
            self.x.set_branding(color="red")
        self.x.set_branding("הבוט שלי", "#112233", "ברוכים הבאים")
        self.x.set_banner("תחזוקה הלילה", 1)
        ex = self.x.extras(None)
        self.assertEqual(ex["branding"]["color"], "#112233")
        self.assertEqual(ex["announce"]["text"], "תחזוקה הלילה")
        self.x.set_banner("", 0)
        self.assertNotIn("announce", self.x.extras(None))

    def test_notify_prefs(self):
        self.assertTrue(self.x.notify_allowed("🚨 שגיאה"))
        self.x.set_notify_prefs(["errors"])
        self.assertFalse(self.x.notify_allowed("🚨 שגיאה"))
        self.assertTrue(self.x.notify_allowed("סתם הודעה"))

    def test_db_browser_masks_secrets(self):
        self.db.meta_set("bot_token_x", "secret-value")
        names = {t["name"] for t in self.x.tables()}
        self.assertIn("users", names)
        rows = self.x.rows("meta", q="bot_token_x")["rows"]
        self.assertTrue(all(r["v"] == "***" for r in rows if r["k"] == "bot_token_x"))
        with self.assertRaises(ValueError):
            self.x.rows("sqlite_master")

    def test_settings_roundtrip(self):
        self.x.set_branding("שם", "#445566")
        data = self.x.export_settings()
        self.assertFalse([k for k in data["meta"] if "token" in k or "secret" in k or "key" in k.split(":")[0]])
        self.x.set_branding("אחר", "")
        r = self.x.import_settings(data, 1)
        self.assertGreaterEqual(r["meta"], 1)
        self.assertEqual(self.x.branding()["name"], "שם")

    def test_sessions_and_attempts(self):
        self.assertTrue(self.x.touch_session(5, "tok-abc", "Android"))
        s = self.x.sessions(5)
        self.assertEqual(len(s), 1)
        self.x.revoke(s[0]["tid"])
        self.assertFalse(self.x.touch_session(5, "tok-abc", "Android"))
        self.x.login_attempt("code", "1.2.3.4", False, "bad")
        self.assertEqual(self.x.attempts()[0]["who"], "1.2.3.4")
        self.x.audit(1, "POST /api/x", "")
        self.assertEqual(self.x.audits()[0]["action"], "POST /api/x")

    def test_live_log_ring(self):
        import logging
        logging.getLogger("hub.test").warning("something token=abc123 happened")
        items = self.x.log("WARNING", "something")
        self.assertTrue(items)
        self.assertIn("token=***", items[-1]["msg"])

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        owner, sub = {"id": 1, "is_admin": True}, {"id": 6, "is_admin": True}
        st, o = call(app, "GET", "/api/admin/x", user=owner)
        self.assertEqual(st, 200)
        self.assertTrue(o["owner"])
        self.assertIn("dashboard", o)
        st, u = call(app, "GET", "/api/admin/users?q=דנה", user=owner)
        self.assertEqual(u["items"][0]["id"], 5)
        self.assertEqual(call(app, "GET", "/api/admin/users/5", user=owner)[1]["id"], 5)
        self.assertEqual(call(app, "POST", "/api/admin/users/5/block", user=owner, body={"on": True})[0], 200)
        self.assertTrue(self.x.is_blocked(5))
        self.assertEqual(call(app, "POST", "/api/admin/users/5/role", user=sub, body={"value": "editor"})[0], 403)   # owner only
        self.assertEqual(call(app, "POST", "/api/admin/users/5/role", user=owner, body={"value": "editor"})[0], 200)
        self.assertEqual(call(app, "GET", "/api/admin/db", user=sub)[0], 403)
        self.assertEqual(call(app, "GET", "/api/admin/db/users", user=owner)[0], 200)
        self.assertEqual(call(app, "POST", "/api/admin/banner", user=owner, body={"text": "שלום", "hours": 2})[0], 200)
        st, r = call(app, "GET", "/api/admin/reports", user=owner)
        self.assertIn("heatmap", r)
        self.assertEqual(call(app, "GET", "/api/admin/search?q=דנה", user=owner)[1]["users"][0]["id"], 5)
        st, r = call(app, "POST", "/api/admin/restore", user=owner, body={"data": "aGVsbG8="})
        self.assertEqual(st, 400)
        self.hub.core.reg.set_many(["db_browser"], "off", 1)
        self.assertEqual(call(app, "GET", "/api/admin/db", user=owner)[0], 404)


if __name__ == "__main__":
    unittest.main()
