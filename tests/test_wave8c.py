"""Wave 8 part C (2.22.0): security and privacy."""
import asyncio
import io
import json
import logging
import os
import sys
import time
import unittest
import zipfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features, security  # noqa: E402
from app.sec import SecretFilter, Throttle, clean_text  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave8c_keys.txt"), encoding="utf-8").read().split()


def run(c):
    return asyncio.run(c)


def req(ip="1.2.3.4", **headers):
    return SimpleNamespace(headers={"x-forwarded-for": ip, **headers}, client=None)


class SecTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.s = self.hub.sec
        self.db = self.hub.db
        self.hub.core.reg.set_many(KEYS + ["roles", "user_block", "feedback_form"], "on", 1, with_deps=True)
        self.hub.community.seen(5, {"first_name": "דנה"})

    def test_all_live(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)

    def test_clean_text(self):
        self.assertEqual(clean_text("<b>שלום</b>‮abc\x07"), "שלוםabc")
        self.hub.core.reg.set_many(["sanitize_free_text"], "off", 1)
        self.assertEqual(clean_text("<b>x</b>"), "<b>x</b>")

    def test_sanitize_in_feedback(self):
        fid = self.hub.community.add_feedback(5, "<script>alert(1)</script>רעיון טוב")
        self.assertEqual(self.db.one("SELECT text FROM feedback WHERE id=?", (fid,))["text"], "alert(1)רעיון טוב")

    def test_secret_filter(self):
        rec = logging.LogRecord("x", logging.INFO, "", 0, "token=abcdef123456 and bot123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", None, None)
        SecretFilter().filter(rec)
        self.assertNotIn("abcdef123456", rec.getMessage())
        self.assertNotIn("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", rec.getMessage())

    def test_session_expiry_and_rotation(self):
        now = int(time.time())
        self.assertEqual(self.s.token_ok(5, now), "")
        self.assertIn("ימים", self.s.token_ok(5, now - 40 * 86400))
        self.assertIn("ימים", self.s.token_ok(5, 0))                         # an old token without a date
        self.s.rotate(1)
        self.assertIn("החליף", self.s.token_ok(5, now - 10))
        time.sleep(0.01)
        self.assertEqual(self.s.token_ok(5, int(time.time()) + 1), "")

    def test_login_throttle(self):
        r = req()
        for _ in range(6):
            self.s.login_failed(r, "x")
        self.assertGreater(self.s.login_allowed(r), 0)
        self.assertGreater(self.s.login_allowed(req("9.9.9.9"), "x"), 0)        # the same target from elsewhere
        self.assertEqual(self.s.login_allowed(req("9.9.9.9")), 0)

    def test_throttle(self):
        t = Throttle()
        self.assertTrue(all(t.hit("k", 3, 60, 10) for _ in range(3)))
        self.assertFalse(t.hit("k", 3, 60, 10))
        self.assertTrue(t.is_blocked("k"))

    def test_admin_gate(self):
        self.hub.s.admin_ids = {1, 2}
        # csrf
        self.assertEqual(self.s.admin_gate(1, "POST", "/api/admin/x", {})[0], 403)
        h = {"X-Requested-With": "hub"}
        # 2-step on a dangerous path
        self.assertEqual(self.s.admin_gate(1, "POST", "/api/admin/broadcast", h)[0], 428)
        self.assertIsNone(self.s.admin_gate(1, "POST", "/api/admin/broadcast", {**h, "X-Confirm": "yes"}))
        # two admins
        g = self.s.admin_gate(1, "POST", "/api/admin/restore", {**h, "X-Confirm": "yes"})
        self.assertEqual(g[0], 409)
        pid = self.db.one("SELECT id FROM pending_actions")["id"]
        self.assertIn("עצמך", self.s.approve(pid, 1, True))
        self.assertEqual(self.s.approve(pid, 2, True), "אושר")
        self.assertIsNone(self.s.admin_gate(1, "POST", "/api/admin/restore", {**h, "X-Confirm": "yes"}))
        self.assertEqual(self.s.admin_gate(1, "POST", "/api/admin/restore", {**h, "X-Confirm": "yes"})[0], 409)   # one use
        # allowlist
        self.hub.admin.set_role(6, "sub_admin")
        self.assertEqual(self.s.admin_gate(6, "GET", "/api/admin/x", {})[0], 403)
        self.db.meta_set("sec:admin_allow", "6")
        self.assertIsNone(self.s.admin_gate(6, "GET", "/api/admin/x", {}))

    def test_age_gate(self):
        mid = self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:a','movie','למבוגרים',?)", (time.time(),))
        self.db.x("UPDATE movies SET age=18 WHERE id=?", (mid,))
        self.assertTrue(self.s.age_needed(5, mid))
        self.assertFalse(self.s.age_needed(1, mid))
        self.s.age_confirm(5)
        self.assertFalse(self.s.age_needed(5, mid))

    def test_report_and_resolve(self):
        mid = self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:a','movie','בעייתי',?)", (time.time(),))
        rid = self.s.report(5, "movie", mid, "hate", "<b>פוגעני</b>")
        with self.assertRaises(ValueError):
            self.s.report(5, "movie", mid, "hate")
        with self.assertRaises(ValueError):
            self.s.report(5, "movie", mid, "nonsense")
        r = self.s.reports()[0]
        self.assertEqual((r["id"], r["title"], r["note"]), (rid, "בעייתי", "פוגעני"))
        self.s.resolve_report(rid, "hide", 1)
        self.assertEqual(self.db.one("SELECT hidden FROM movies WHERE id=?", (mid,))["hidden"], 1)
        self.assertEqual(self.s.reports(), [])

    def test_takedown(self):
        mid = self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:a','movie','יצירה',?)", (time.time(),))
        with self.assertRaises(ValueError):
            self.s.takedown("א", "bad", "x", "", "קצר")
        r = self.s.takedown("חברת סרטים", "legal@example.com", "יצירה", f"https://x/movies.html#m={mid}", "אנחנו בעלי הזכויות ביצירה הזו")
        self.assertTrue(r["hidden"])
        self.assertEqual(self.db.one("SELECT hidden FROM movies WHERE id=?", (mid,))["hidden"], 1)
        self.s.decide_takedown(r["id"], False, "לא הוכחו זכויות", 1)
        self.assertEqual(self.db.one("SELECT hidden FROM movies WHERE id=?", (mid,))["hidden"], 0)
        self.assertEqual(self.s.takedowns()[0]["status"], "rejected")

    def test_consent(self):
        self.assertTrue(self.s.needs_consent(5))
        self.s.consent(5)
        self.assertFalse(self.s.needs_consent(5))
        self.assertFalse(self.s.needs_consent(1))

    def test_downloads_and_files(self):
        with self.assertRaises(ValueError):
            self.s.check_download(5, "https://evil.example/setup.exe")
        self.s.check_download(5, "https://www.youtube.com/watch?v=abc")
        self.assertEqual(self.s.dl_log()[0]["url"], "https://www.youtube.com/watch?v=abc")
        from app.jobs import JobError
        with self.assertRaises(JobError):
            self.hub.jobs.start_download(5, "https://example.com/tool.bat")
        from app import files
        msg = {"chat": {"id": 1}, "message_id": 9, "document": {"file_id": "f", "file_unique_id": "u", "file_name": "virus.exe", "file_size": 10,
                                                                 "mime_type": "application/x-msdownload"}}
        self.assertIsNone(files.index_message(self.db, msg))

    def test_forget_and_export(self):
        self.db.x("INSERT INTO chat_log(user_id,role,content,ts) VALUES(5,'user','סוד',?)", (time.time(),))
        self.hub.admin.block(5, True)
        data = self.s.export(5)
        self.assertIn("chat_log", data)
        self.assertEqual(data["account"]["id"], 5)
        done = self.s.forget(5)
        self.assertIn("chat_log", done)
        self.assertTrue(self.hub.admin.is_blocked(5))                         # protections stay
        self.assertIsNotNone(self.db.one("SELECT 1 FROM users WHERE id=5"))   # the account stays

    def test_dup_accounts_no_trial(self):
        self.hub.core.reg.set_many(["trial_period"], "on", 1, with_deps=True)
        for uid in (11, 12, 13):
            self.hub.community.seen(uid)
            run(self.s.on_app_seen(uid, req("5.6.7.8")))
        self.assertFalse(self.s.trial_blocked(11))
        self.assertTrue(self.s.trial_blocked(13))
        self.assertEqual(self.hub.community.quota_bonus(13), 0)
        self.assertGreater(self.hub.community.quota_bonus(11), 0)

    def test_suspicious_login(self):
        sent = []

        async def send(uid, kind, text, **kw):
            sent.append((uid, text))
            return True
        self.hub.notifs.send = send
        run(self.s.on_app_seen(5, req(**{"cf-ipcountry": "IL"})))
        run(self.s.on_app_seen(5, req(**{"cf-ipcountry": "IL"})))
        self.assertEqual(sent, [])
        run(self.s.on_app_seen(5, req(**{"cf-ipcountry": "BR"})))
        self.assertEqual(len(sent), 1)
        self.assertIn("BR", sent[0][1])

    def test_secrets_audit(self):
        self.hub.s.secret_key = "k"
        a = {x["name"]: x for x in self.s.secrets_audit()}
        self.assertEqual(a["SECRET_KEY"]["level"], "bad")
        self.db.meta_set("tmdb_key_enc", security.encrypt("k", "abc"))
        a = {x["name"]: x for x in self.s.secrets_audit()}
        self.assertEqual(a["סודות שמורים במסד"]["level"], "ok")

    def test_update_zip_scan(self):
        from app.updater import UpdateError, read_update
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("tg-free-hub/app/version.py", 'APP_VERSION = "9.9.9"')
            z.writestr("tg-free-hub/app/main.py", "x = 1")
            z.writestr("tg-free-hub/requirements.txt", "")
            z.writestr("tg-free-hub/app/evil.exe", "MZ")
        with self.assertRaises(UpdateError):
            read_update(buf.getvalue())

    def test_short_id(self):
        self.assertEqual(self.s.short_id(123456789), "…6789")

    def test_asgi_headers_scrape_and_errors(self):
        from app.sec_web import SecurityASGI
        app = SimpleNamespace(state=SimpleNamespace(hub=self.hub))

        async def ok_app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})

        async def boom(scope, receive, send):
            raise RuntimeError("secret internals")
        out = []

        async def send(m):
            out.append(m)
        scope = {"type": "http", "app": app, "method": "GET", "path": "/api/x", "headers": [(b"x-forwarded-for", b"8.8.8.8")], "scheme": "https"}
        run(SecurityASGI(ok_app)(scope, None, send))
        hdrs = dict(out[0]["headers"])
        self.assertEqual(hdrs[b"x-content-type-options"], b"nosniff")
        self.assertIn(b"frame-ancestors", hdrs[b"content-security-policy"])
        out.clear()
        self.hub.monitor.report = lambda *a, **k: asyncio.sleep(0)
        run(SecurityASGI(boom)(scope, None, send))
        self.assertEqual(out[0]["status"], 500)
        self.assertNotIn(b"internals", out[1]["body"])
        out.clear()
        self.hub.features.set_cfg("anti_scrape", per_min=2)
        for _ in range(3):
            run(SecurityASGI(ok_app)(scope, None, send))
        self.assertEqual(out[-2]["status"], 429)
        out.clear()
        big = {**scope, "ip": "", "headers": [(b"content-length", str(5 * 2**20).encode()), (b"x-forwarded-for", b"7.7.7.7")], "method": "POST"}
        run(SecurityASGI(ok_app)(big, None, send))
        self.assertEqual(out[0]["status"], 413)

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        u = {"id": 5, "is_admin": False}
        st, r = call(app, "GET", "/api/me/sec", user=u)
        self.assertTrue(r["consent_needed"])
        self.assertEqual(call(app, "POST", "/api/me/consent", user=u)[0], 200)
        self.assertEqual(call(app, "GET", "/api/me/data", user=u)[0], 200)
        self.assertEqual(call(app, "POST", "/api/report", user=u, body={"kind": "movie", "ref": 1, "reason": "spam"})[0], 200)
        st, r = call(app, "GET", "/api/admin/sec", user={"id": 1, "is_admin": True})
        self.assertEqual(st, 200)
        self.assertIn("audit", r)
        self.assertEqual(json.loads(json.dumps(r["reports"]))[0]["reason"], "spam")


if __name__ == "__main__":
    unittest.main()
