"""Wave 8 part D (2.23.0): development tools and the bug fixes."""
import asyncio
import io
import json
import logging
import os
import sys
import tempfile
import time
import unittest
import zipfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.devtools import JsonFormatter, config_diff, migrate, summary, validate_settings  # noqa: E402
from app.telegram import TG, TGError, split_text  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave8d_keys.txt"), encoding="utf-8").read().split()
FIXED = ["code_style_check", "type_hints_cover", "tests_parse_names", "tests_api_smoke", "seed_demo_data", "dev_env_script", "bug_unused_job_var",
         "bug_fts_special", "bug_backup_noadmin", "bug_default_secret", "bug_dirty_meta", "bug_catalog_loop_overlap", "bug_job_cancel_cleanup",
         "bug_big_message_split", "bug_callback_expired", "bug_he_digits", "bug_year_title", "bug_series_nospace", "bug_tmdb_ratelimit",
         "bug_poster_http", "bug_stale_stats", "bug_empty_catalog_home", "bug_double_send", "bug_timezone", "bug_music_quota_reset", "bug_zip_slip"]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(c):
    return asyncio.run(c)


class DevTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.d = self.hub.dev
        self.db = self.hub.db
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)

    def test_keys(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)
        for k in FIXED:
            self.assertIn(k, features.FIXED, k)
        from tests._tree import staged
        if staged():
            return                                      # an update from the bot: those files are not part of it
        for f in (".github/workflows/tests.yml", "mypy.ini", "scripts/dev_setup.sh", "scripts/seed.py", "Makefile"):
            self.assertTrue(os.path.exists(os.path.join(ROOT, f)), f)

    def test_config_schema_and_diff(self):
        s = self.hub.s
        s.public_url = "http://x.com/"
        s.send_mode = "weird"
        names = {i["name"] for i in validate_settings(s)}
        self.assertTrue({"PUBLIC_URL", "SEND_MODE"} <= names)
        diff = config_diff(s, self.hub.core.reg)
        self.assertIn("SECRET_KEY", {x["name"] for x in diff["settings"]})
        self.assertEqual(next(x for x in diff["settings"] if x["name"] == "SECRET_KEY")["value"], "***")
        self.assertIn("metrics_endpoint", {x["key"] for x in diff["switches"]})

    def test_json_logging(self):
        rec = logging.LogRecord("hub", logging.WARNING, "", 0, "שלום %s", ("עולם",), None)
        d = json.loads(JsonFormatter().format(rec))
        self.assertEqual((d["level"], d["msg"]), ("WARNING", "שלום עולם"))

    def test_migrations(self):
        done = migrate(self.db)
        self.assertTrue(done)
        self.assertEqual(migrate(self.db), [])                                   # once
        self.assertTrue(self.db.one("SELECT 1 FROM schema_migrations WHERE version=2"))

    def test_metrics_and_debug(self):
        txt = self.d.metrics()
        self.assertIn("hub_users_total", txt)
        self.assertIn('hub_info{version="', txt)
        tok = self.d.debug_token(new=True)
        self.assertTrue(self.d.debug_ok(tok))
        self.assertFalse(self.d.debug_ok("nope"))
        try:
            raise ValueError("boom")
        except ValueError as e:
            self.assertIn("ValueError: boom", self.d.error_details(e))

    def test_docs_examples_links_changelog(self):
        from tests._tree import has
        if not has("FEATURES_HE.md", "CHANGELOG_HE.md"):
            self.skipTest("an update from the bot without the guides")
        self.assertTrue(any(x["name"] == "FEATURES_HE.md" for x in self.d.docs()))
        ex = {x["name"]: x for x in self.d.examples()}
        self.assertTrue({"hello", "counter", "daily_quote"} <= set(ex))
        self.assertIn("def register(api)", ex["hello"]["code"])
        links = self.d.link_check()
        self.assertTrue(all("ok" in x for x in links))
        md = self.d.changelog(3)
        self.assertTrue(md.startswith("# רשימת שינויים"))
        self.assertGreaterEqual(md.count("\n## "), 3)
        self.assertEqual(summary("....\n12 passed in 1.0s"), "12 passed in 1.0s")

    def test_example_plugins_load(self):
        from app.plugins.manager import PluginAPI, Registry
        for name in ("hello", "counter", "daily_quote"):
            ns = {}
            exec(compile(open(os.path.join(ROOT, "app", "plugins", "examples", f"{name}.py"), encoding="utf-8").read(), name, "exec"), ns)
            reg = Registry()
            ns["register"](PluginAPI(name, reg))
            self.assertTrue(reg.commands, name)

    def test_routes(self):
        from app.main import create_app
        app = create_app(self.hub.s)
        r = self.d.routes(app)
        self.assertTrue(any(x["path"] == "/api/admin/dev" for x in r))

    def test_dry_run_update(self):
        from app import boot
        from app.updater import Updater
        up = Updater(self.hub)
        stage_root = tempfile.mkdtemp()
        orig = boot.releases_dir
        boot.releases_dir = lambda: __import__("pathlib").Path(stage_root)
        up.check_import = lambda stage: (True, "VERSION 9.9.9")
        up.run_tests = lambda stage: (False, "FAIL: test_x (tests.test_a.T)\n----\nRan 4 tests in 1.0s\n\nFAILED (failures=1)")
        try:
            r = run(up.dry_run({"version": "9.9.9", "data": {"app/version.py": b'APP_VERSION = "9.9.9"'}, "tests": True}))
        finally:
            boot.releases_dir = orig
        self.assertTrue(r["loads"])
        self.assertFalse(r["tests"])
        self.assertIn("FAILED", r["summary"])
        self.assertEqual(os.listdir(stage_root), [])                                # nothing left, nothing installed

    def test_auto_tests_blocks_force(self):
        from app.updater import Updater, UpdateError
        up = Updater(self.hub)
        up.supported = lambda: True
        up.launcher_ok = lambda: True
        with self.assertRaises(UpdateError):
            run(up.install(1, info={"version": "9.9.9", "data": {}, "tests": True, "new_reqs": []}, force=True))

    # ---------------------------------------------------------------- the bug fixes
    def test_split_text(self):
        t = ("שורה\n" * 1500)
        parts = split_text(t, 4000)
        self.assertTrue(all(len(p) <= 4000 for p in parts))
        self.assertEqual("".join(p + "\n" for p in parts).count("שורה"), 1500)
        self.assertFalse(parts[0].endswith("שור"))

    def test_send_message_keeps_parse_mode(self):
        calls = []

        class C:
            async def post(self, url, json=None, timeout=None):
                calls.append(json)
                return SimpleNamespace(json=lambda: {"ok": True, "result": {"message_id": 1}})
        tg = TG("1:T", C())
        run(tg.send_message(1, "<b>x</b>\n" * 1200, parse_mode="HTML", reply_markup={"inline_keyboard": []}))
        self.assertGreater(len(calls), 1)
        self.assertTrue(all(c.get("parse_mode") == "HTML" for c in calls))
        self.assertTrue("reply_markup" in calls[-1] and "reply_markup" not in calls[0])

    def test_old_callback_is_not_an_error(self):
        class C:
            async def post(self, url, json=None, timeout=None):
                return SimpleNamespace(json=lambda: {"ok": False, "error_code": 400, "description": "Bad Request: query is too old and response timeout expired"})
        self.assertFalse(run(TG("1:T", C()).call("answerCallbackQuery", callback_query_id="x")))
        with self.assertRaises(TGError):
            run(TG("1:T", C()).call("sendMessage", chat_id=1, text="x"))

    def test_dirty_meta(self):
        self.db.dirty = False
        self.db.meta_set("perf:check_cursor", "5")
        self.assertFalse(self.db.dirty)
        self.db.meta_set("branding", "{}")
        self.assertTrue(self.db.dirty)

    def test_fts_special(self):
        from app import files
        self.db.x("INSERT INTO files(file_unique_id,file_id,name,size,kind,chat_id,message_id,added) VALUES('u1','f1',?,1,'video',1,1,?)",
                  ("צאק נוריס.mkv", time.time()))
        self.assertTrue(files.search(self.db, "צ'אק"))

    def test_poster_https_and_double_send(self):
        from app.movies.tmdb import img
        self.assertEqual(img("http://x/p.jpg"), "https://x/p.jpg")
        self.assertTrue(img("/p.jpg").startswith("https://image.tmdb.org/"))
        mid = self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:a','movie','א',?)", (time.time(),))
        sid = self.db.x("INSERT INTO movie_sources(movie_id,ref,src) VALUES(?,'x','lib')", (mid,))
        gate = asyncio.Event()

        async def slow(source_id, uid):
            await gate.wait()
            return "f.mkv"
        self.hub.movies._send = slow
        from app.movies import MovieError

        async def go():
            t1 = asyncio.create_task(self.hub.movies.send(sid, 5))
            await asyncio.sleep(0)
            with self.assertRaises(MovieError):
                await self.hub.movies.send(sid, 5)                                   # a double tap while the first is on its way
            gate.set()
            return await t1
        self.assertEqual(run(go()), "f.mkv")

    def test_stats_cached_and_empty_home(self):
        a = self.hub.movies.stats()
        self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:z','movie','ז',?)", (time.time(),))
        self.assertEqual(self.hub.movies.stats()["titles"], a["titles"])           # 20 seconds of cache
        self.hub.movies._stats_c = None
        self.assertEqual(self.hub.movies.stats()["titles"], a["titles"] + 1)
        fresh = make_hub()
        h = fresh.movies._home()
        self.assertEqual(set(h), {"stats", "hero", "rows", "genres", "groups", "suggest"})

    def test_music_day_is_israel(self):
        self.assertEqual(self.hub.music.today(), features.today())

    def test_build_lock(self):
        import threading
        self.hub.movies.build()
        self.assertIsInstance(self.hub.movies.__dict__["_tlock"], type(threading.Lock()))

    def test_zip_slip_refused(self):
        from app.updater import UpdateError, read_update
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../../etc/x.py", "x")
        with self.assertRaises(UpdateError):
            read_update(buf.getvalue())

    def test_read_split_connection(self):
        d = tempfile.mkdtemp()
        from app.db import DB
        db = DB(os.path.join(d, "t.db"))
        db.read_split = True
        db.x("INSERT INTO meta(k,v) VALUES('a','1')")
        self.assertEqual(db.one("SELECT v FROM meta WHERE k='a'")["v"], "1")
        self.assertIsNotNone(db._local.conn)                                          # read on its own connection
        with db._lock:
            self.assertEqual(db.one("SELECT v FROM meta WHERE k='a'")["v"], "1")     # inside the writer: the main one

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        owner = {"id": 1, "is_admin": True}
        st, r = call(app, "GET", "/api/admin/dev", user=owner)
        self.assertEqual(st, 200)
        self.assertIn("metrics_url", r)
        tok = r["metrics_url"].split("token=")[1]
        self.assertEqual(call(app, "GET", f"/metrics?token={tok}")[0], 200)
        self.assertEqual(call(app, "GET", "/metrics?token=bad")[0], 403)
        self.assertEqual(call(app, "GET", "/api/app/version")[1]["show"], True)
        self.assertEqual(call(app, "GET", "/api/admin/dev/routes", user=owner)[0], 200)


if __name__ == "__main__":
    unittest.main()
