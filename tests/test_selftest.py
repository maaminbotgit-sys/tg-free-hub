import json
"""/selftest (update / APK / code backup checks), the one-tap movies app, and the download quality buttons."""
import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import _httpx_stub

_httpx_stub.install()

from app import boot  # noqa: E402
from app.apk import ApkError  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.media import net  # noqa: E402
from app.syscheck import BAD, OK, WARN, SelfTest, code_zip  # noqa: E402
from app.updater import read_update  # noqa: E402
from tests.fake_github import FakeGitHub  # noqa: E402
from tests.test_apk import TOKEN, make as make_apk  # noqa: E402
from tests.test_selfsync import code_tree  # noqa: E402
from tests.test_update import Env, make_hub  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def run(c):
    return asyncio.run(c)


class UpdateChecks(unittest.TestCase):
    def test_without_the_launcher_says_how_to_fix(self):
        old = os.environ.pop("HUB_BOOT", None)
        try:
            hub, tg, _ = make_hub()
            lines = run(SelfTest(hub).update_checks())
        finally:
            if old is not None:
                os.environ["HUB_BOOT"] = old
        self.assertEqual(lines[0][0], BAD)
        self.assertIn("docker-update.sh", lines[0][1])

    def test_with_the_launcher(self):
        with Env():
            hub, tg, _ = make_hub()
            lines = run(SelfTest(hub).update_checks())
        icons = dict((t.split(" ")[0], i) for i, t in lines)
        self.assertEqual(lines[0][0], OK)
        self.assertTrue(any("ניתנת לכתיבה" in t and i == OK for i, t in lines))
        self.assertTrue(any("pip" in t for i, t in lines))
        self.assertTrue(icons)

    def test_code_zip_is_a_valid_update(self):
        files, _ = read_update(code_zip(ROOT))
        self.assertIn("app/version.py", files)
        self.assertIn("web/music.html", files)
        self.assertFalse(any("__pycache__" in p for p in files))

    def test_dry_run_switches_nothing(self):
        with Env() as data:
            hub, tg, exits = make_hub()
            t = SelfTest(hub)
            t.root = ROOT
            hub.updater.run_tests = lambda stage: (True, "Ran 3 tests in 0.1s\n\nOK")
            ok, text = run(t.dry_run())
            self.assertTrue(ok, text)
            self.assertIn("3 בדיקות", text)
            self.assertFalse((data / "releases" / "_selftest").exists())     # the side folder is removed
            self.assertFalse(boot.load_state().get("active"))                # nothing was switched
            self.assertEqual(exits, [])
            hub.updater.run_tests = lambda stage: (False, "FAIL: test_x (tests.test_a.T)\nRan 1 test\n\nFAILED (failures=1)")
            ok, text = run(t.dry_run())
            self.assertFalse(ok)
            self.assertIn("test_x", text)


class ApkAndBackupChecks(unittest.TestCase):
    def test_apk_token_and_scopes(self):
        hub, tg, gh, ai = make_apk()
        t = SelfTest(hub)
        self.assertEqual(run(t.apk_checks(1))[0][0], BAD)
        run(hub.apk.connect(1, TOKEN))
        gh.scopes = "repo, workflow"
        lines = run(t.apk_checks(1))
        self.assertTrue(any(i == OK and "repo ו-workflow" in x for i, x in lines))
        self.assertTrue(any(i == WARN and "אפליקציית הסרטים" in x for i, x in lines))   # no real build yet
        gh.scopes = "repo"
        self.assertTrue(any(i == BAD and "workflow" in x for i, x in run(t.apk_checks(1))))
        gh.scopes = None
        self.assertTrue(any(i == WARN and "fine-grained" in x for i, x in run(t.apk_checks(1))))

    def test_code_backup_saves_and_reads_back(self):
        hub, tg, _ = make_hub()
        t = SelfTest(hub)
        self.assertEqual(run(t.code_backup())[0][0], BAD)
        gh = FakeGitHub(login="botcode")
        hub.selfsync._http = gh
        d = Path(tempfile.mkdtemp())
        try:
            code_tree(d)
            hub.selfsync.root = d
            run(hub.selfsync.connect(TOKEN))
            lines = run(t.code_backup())
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(lines[0][0], OK)
        self.assertTrue(any("אומת מול GitHub" in x for _, x in lines), lines)

    def test_selftest_command_shows_three_parts(self):
        hub, tg, gh, ai = make_apk()
        bot = Bot(hub)
        run(bot.handle({"message": {"message_id": 1, "chat": {"id": 1, "type": "private"}, "from": {"id": 1}, "text": "/selftest"}}))
        edits = [p.get("text", "") for m, p in tg.calls if m == "editMessageText"]
        final = edits[-1]
        for part in ("1️⃣", "2️⃣", "3️⃣"):
            self.assertIn(part, final)
        self.assertNotIn("⏳ בודק", final)


class MoviesApp(unittest.TestCase):
    def test_one_tap_build_then_new_version(self):
        hub, tg, gh, ai = make_apk()
        with self.assertRaises(ApkError):
            hub.apk.movies_url()                                    # no https address
        hub.s.public_url = "https://bot.example.com"
        run(hub.apk.connect(1, TOKEN))
        b = run(hub.apk.movies_app(1))
        row = hub.apk.app(1, b["app_id"])
        self.assertEqual((row["name"], row["url"], row["slug"]), ("הסרטים", "https://bot.example.com/movies.html?app=1", "movies"))
        self.assertIn("octo/apk-movies", gh.repos)
        self.assertTrue(row["icon"])                                # the film icon, not a letter
        gh.finish("octo/apk-movies")
        run(hub.apk.tick())
        hub.db.x("UPDATE apk_apps SET name='סרטים ומוזיקה' WHERE id=?", (b["app_id"],))   # what 2.5.0/2.5.1 built
        b2 = run(hub.apk.movies_app(1))
        self.assertEqual(b2["app_id"], b["app_id"])                 # the same app: a new version, not a new app
        self.assertEqual(b2["version"], "1.0.1")
        self.assertEqual(len(hub.apk.apps(1)), 1)
        self.assertEqual(hub.apk.app(1, b["app_id"])["name"], "הסרטים")   # movies only again
        app_json = json.loads(gh.files("octo/apk-movies")["app.json"])
        self.assertEqual(app_json["name"], "הסרטים")                 # the name reaches the build

    def test_three_separate_apps(self):
        hub, tg, gh, ai = make_apk()
        hub.s.public_url = "https://bot.example.com"
        run(hub.apk.connect(1, TOKEN))
        ids = {}
        for kind in ("movies", "music", "admin"):
            b = run(hub.apk.bot_app(1, kind))
            ids[kind] = b["app_id"]
        self.assertEqual(len(set(ids.values())), 3)                 # three apps, three packages
        rows = {k: hub.apk.app(1, i) for k, i in ids.items()}
        self.assertEqual(rows["music"]["url"], "https://bot.example.com/music.html?app=1")
        self.assertEqual(rows["admin"]["url"], "https://bot.example.com/index.html?app=1&tab=admin")
        self.assertEqual((rows["music"]["name"], rows["admin"]["name"]), ("המוזיקה", "ניהול הבוט"))
        self.assertEqual(len({r["package"] for r in rows.values()}), 3)
        self.assertEqual(hub.apk.bot_app_row(1, "music")["id"], ids["music"])
        self.assertTrue(rows["admin"]["icon"])

    def test_admin_app_is_for_admins_only(self):
        hub, tg, gh, ai = make_apk(apk_access="users")
        hub.s.public_url = "https://bot.example.com"
        run(hub.apk.connect(2, TOKEN))
        with self.assertRaises(ApkError):
            run(hub.apk.bot_app(2, "admin"))
        b = run(hub.apk.bot_app(2, "music"))                        # the music app is fine for a user
        self.assertTrue(b["app_id"])


class DownloadButtons(unittest.TestCase):
    def setUp(self):
        from tests.test_media import FakeTG2
        from app.ai.router import AIRouter
        from app.config import Settings
        from app.db import DB
        from app.hub import Hub
        from app.jobs import Jobs
        from tests.test_core import FakeClient
        self.s = Settings(bot_token="1:T", admin_ids={1}, secret_key="k", download_admin_only=False, allowed_ids={2})
        self.db = DB(":memory:")
        self.tg = FakeTG2()
        self.hub = Hub(self.s, self.db, self.tg, AIRouter(self.db, "k", FakeClient([]), 5))
        self.hub.jobs = Jobs(self.hub)
        self.bot = Bot(self.hub)
        self.fetched = []

        async def fake_fetch(url, d, mb, audio=False, progress=lambda a, b: None, **kw):
            self.fetched.append((audio, kw))
            p = os.path.join(d, "a.mp3" if audio else "v.mp4")
            open(p, "wb").write(b"0" * 100)
            return p
        orig, orig_check = net.fetch, net.check_url
        net.fetch, net.check_url = fake_fetch, lambda u, allow_private=False: u
        self.addCleanup(lambda: setattr(net, "fetch", orig) or setattr(net, "check_url", orig_check))

    def msg(self, text):
        return {"message": {"message_id": 5, "chat": {"id": 2, "type": "private"}, "from": {"id": 2}, "text": text}}

    def cb(self, data):
        return {"callback_query": {"id": "c", "from": {"id": 2}, "data": data, "message": {"chat": {"id": 2}, "message_id": 7}}}

    async def drain(self):
        for _ in range(30):
            await asyncio.sleep(0.01)
            if all(j.status not in ("queued", "running") for j in self.hub.jobs.items.values()):
                return

    def test_ask_mode_shows_qualities_and_formats(self):
        from unittest import mock
        from app import prefs
        from app.media.common import MediaError
        prefs.set_(self.hub, 2, ask=True)
        # the server has yt-dlp and the internet: reading the link for real would change the buttons. Here the link
        # can't be read, so the usual quality buttons come (the path this test is about)
        p = mock.patch("app.media.probe.probe", side_effect=MediaError("No module named 'yt_dlp'"))
        p.start()
        self.addCleanup(p.stop)

        async def go():
            await self.bot.handle(self.msg("/dl https://youtu.be/XGtSJyjF8CA"))
            kb = self.tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
            labels = [b["text"] for row in kb for b in row]
            self.assertTrue(any("480p" in x for x in labels))
            self.assertFalse(any("1080p" in x for x in labels))         # above this user's limit (720)
            data = next(b["callback_data"] for row in kb for b in row if "480p" in b["text"])
            await self.bot.handle(self.cb(data))
            await self.drain()
        run(go())
        self.assertEqual(self.fetched[-1], (False, {"quality": "480", "fmt": "mp3", "bitrate": 192}))

    def test_direct_mode_uses_defaults_and_args(self):
        async def go():
            await self.bot.handle(self.msg("/dl https://youtu.be/XGtSJyjF8CA m4a"))
            await self.drain()
        run(go())
        self.assertEqual(self.fetched[-1][0], True)
        self.assertEqual(self.fetched[-1][1]["fmt"], "m4a")
        self.assertIn("M4A", self.tg.sent[0][1])

    def test_prefs_screen_cycles(self):
        from app import prefs
        run(self.bot.handle(self.msg("/dlprefs")))
        self.assertIn("ברירת המחדל", self.tg.sent[-1][1])
        run(self.bot.handle(self.cb("dp:a")))
        self.assertEqual(prefs.get(self.hub, 2)["audio"], "m4a")
        run(self.bot.handle(self.cb("dp:v")))
        self.assertEqual(prefs.get(self.hub, 2)["video"], "360")      # 720 -> next allowed wraps to 360
        run(self.bot.handle(self.cb("dp:ask")))
        self.assertTrue(prefs.get(self.hub, 2)["ask"])


if __name__ == "__main__":
    unittest.main()


class MenuTests(unittest.TestCase):
    def test_slash_menus(self):
        from app.polling import command_lists, setup_commands
        users, admins = command_lists()
        u, a = [c["command"] for c in users], [c["command"] for c in admins]
        self.assertIn("music", u)
        self.assertIn("dlprefs", u)
        self.assertNotIn("selftest", u)                       # admin tools are not shown to everybody
        for c in ("selftest", "update", "stores", "coderepo", "admin", "music", "apk", "clean", "start"):
            self.assertIn(c, a)
        self.assertEqual(len(a), len(set(a)))
        src = (ROOT / "app" / "bot.py").read_text() + (ROOT / "app" / "remote.py").read_text()
        for c in set(u) | set(a):                             # every command in the menu is really handled
            self.assertIn(f'"/{c}"', src, c)
        for c in users + admins:
            self.assertRegex(c["command"], r"^[a-z0-9_]{1,32}$")
            self.assertLessEqual(len(c["description"]), 256)

        class TG:
            def __init__(self):
                self.calls = []

            async def call(self, m, **p):
                self.calls.append((m, p))
        tg = TG()
        run(setup_commands(tg, {5, 7}))
        self.assertEqual(len(tg.calls), 3)
        self.assertNotIn("scope", tg.calls[0][1])
        self.assertEqual([c[1]["scope"]["chat_id"] for c in tg.calls[1:]], [5, 7])

    def test_admin_menu_buttons_all_work(self):
        hub, tg, gh, ai = make_apk()
        bot = Bot(hub)
        from app.admin_ui import TOPICS
        run(bot.admin.home(1))
        self.assertIn("גרסה", tg.sent[-1][1])
        kb = tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
        datas = [b["callback_data"] for row in kb for b in row if "callback_data" in b]
        for t in TOPICS:                                   # every topic menu opens, and every button in it has a handler
            run(bot.admin.a_t(1, 1, t))
            kb = tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
            datas += [b["callback_data"] for row in kb for b in row if "callback_data" in b]
        self.assertIn("st:run", datas)
        self.assertIn("ad:music", datas)
        self.assertIn("ad:dlprefs", datas)
        for d in datas:
            if d.startswith("ad:"):
                self.assertTrue(hasattr(bot.admin, "a_" + d.split(":")[1]), d)


class FixesFromTheServer(unittest.TestCase):
    LOG = ("##[group]Run if [ -z \"$KS_B64\" ]; then\n"
           " \x1b[36;1mif [ -z \"$KS_B64\" ]; then\x1b[0m\n"
           " \x1b[36;1m  echo \"::error title=Signing key missing::The ANDROID_KEYSTORE secret is missing in this repo\"\x1b[0m\n"
           "##[endgroup]\nnpm error code ETARGET\nnpm error notarget No matching version found for @capacitor/app@^7.4.0.\n"
           "##[error]Process completed with exit code 1.\n")

    def test_the_real_reason_is_named_not_the_script_text(self):
        from app.apk.factory import hint
        self.assertIn("Capacitor", hint(self.LOG))
        self.assertNotIn("מפתח החתימה", hint(self.LOG))
        self.assertIn("מפתח החתימה", hint("##[error]The ANDROID_KEYSTORE secret is missing in this repo"))

    def test_capacitor_packages_take_their_own_7x(self):
        from app.apk import template
        deps = template.package_json("x")
        for v in list(deps["dependencies"].values()) + list(deps["devDependencies"].values()):
            self.assertEqual(v, "^7.0.0")

    def test_try_again_puts_in_the_fixed_build_files(self):
        hub, tg, gh, ai = make_apk()
        run(hub.apk.connect(1, TOKEN))
        b = run(hub.apk.create(1, "בדיקה", "url", url="https://example.com"))
        full = hub.apk.app(1, b["app_id"])["repo"]
        old = b'{"dependencies": {"@capacitor/app": "^7.4.0"}}\n'                  # what an older bot wrote
        gh.repos[full]["head"] = gh.commit_direct(full, {"package.json": old})
        gh.finish(full, success=False, log=self.LOG)
        run(hub.apk.tick())
        failed = hub.apk.build(1, b["id"])
        self.assertEqual(failed["status"], "failed")
        run(hub.apk.retry(1, b["id"]))
        self.assertIn(b'"^7.0.0"', gh.files(full)["package.json"])
        self.assertNotIn(b"7.4.0", gh.files(full)["package.json"])

    def test_dry_run_without_test_files(self):
        d = Path(tempfile.mkdtemp())
        try:
            shutil.copytree(ROOT / "app", d / "app", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(ROOT / "web", d / "web")
            shutil.copy(ROOT / "requirements.txt", d / "requirements.txt")
            with Env():
                hub, tg, exits = make_hub()
                t = SelfTest(hub)
                t.root = d
                ok, text = run(t.dry_run())
            self.assertTrue(ok, text)
            self.assertIn("רק הטעינה", text)
        finally:
            shutil.rmtree(d, ignore_errors=True)

