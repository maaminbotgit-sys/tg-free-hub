"""Version 2.2.0: updating the bot by sending it the zip (launcher with trial + automatic rollback, and the updater)."""
import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault("HUB_DISABLE_TTS", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import boot  # noqa: E402
from app.ai.router import AIRouter  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import DB  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.updater import UpdateError, explain, read_update  # noqa: E402
from app.version import APP_VERSION  # noqa: E402
from tests.test_apk import FakeTG  # noqa: E402
from tests.test_core import FakeClient  # noqa: E402


def run(c):
    return asyncio.run(c)


class Env:
    """A temporary data folder (HUB_DATA_DIR) and HUB_BOOT=1, restored afterwards."""

    def __enter__(self):
        self.dir = tempfile.mkdtemp()
        self.old = {k: os.environ.get(k) for k in ("HUB_DATA_DIR", "HUB_BOOT", "HUB_CODE_VERSION")}
        os.environ["HUB_DATA_DIR"] = self.dir
        os.environ["HUB_BOOT"] = "1"
        os.environ.pop("HUB_CODE_VERSION", None)
        return Path(self.dir)

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.dir, ignore_errors=True)


def make_release(data: Path, v: str, child: str) -> None:
    d = data / "releases" / v
    (d / "app").mkdir(parents=True)
    (d / "app" / "__init__.py").write_text("")
    (d / "app" / "version.py").write_text(f'APP_VERSION = "{v}"\n')
    (d / "fakechild.py").write_text(child)


def bot_zip(version: str, tests: dict | None = None, patch: dict | None = None, top: str = "tg-free-hub/") -> bytes:
    """A zip of this bot (app/, web/, requirements.txt) with another version number."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for base in ("app", "web"):
            for p in (ROOT / base).rglob("*"):
                if p.is_file() and "__pycache__" not in p.parts:
                    rel = p.relative_to(ROOT).as_posix()
                    body = p.read_bytes()
                    if rel == "app/version.py":
                        body = f'APP_VERSION = "{version}"\n'.encode()
                    z.writestr(top + rel, (patch or {}).get(rel, body))
        z.writestr(top + "requirements.txt", (ROOT / "requirements.txt").read_bytes())
        z.writestr(top + "README.md", "ignored")
        for name, body in (tests or {}).items():
            z.writestr(top + "tests/" + name, body)
    return b.getvalue()


# =============================================================================== the launcher
class LauncherTests(unittest.TestCase):
    def test_pick_uses_a_release_only_when_it_is_valid_and_not_older_than_the_image(self):
        with Env() as data:
            baked = boot.read_version(boot.ROOT)
            make_release(data, "9.9.0", "")
            self.assertEqual(boot.pick({"active": "9.9.0"}, baked), "9.9.0")
            self.assertEqual(boot.pick({"active": "9.9.0"}, "10.0.0"), "")         # the server image is newer
            self.assertEqual(boot.pick({"active": "9.9.9"}, baked), "")            # not installed
            self.assertEqual(boot.pick({"active": "../x"}, baked), "")
            (data / "releases" / "9.9.0" / "app" / "version.py").write_text('APP_VERSION = "1.0.0"\n')
            self.assertEqual(boot.pick({"active": "9.9.0"}, baked), "")            # folder and version disagree

    def test_web_mode_runs_the_installed_version_not_the_image(self):
        """Real uvicorn puts --app-dir (default: the working folder, /srv) first on the import path. Without passing the
        release folder, the image's old code started instead of the installed version (seen on a server: every
        update from the chat went back after 150 seconds although /health answered)."""
        with Env() as data:
            make_release(data, "9.9.7", "")
            fake = data / "releases" / "9.9.7" / "_deps" / "uvicorn"
            fake.mkdir(parents=True)
            (fake / "__init__.py").write_text("")
            (fake / "__main__.py").write_text(
                "import sys, importlib\n"
                "a = sys.argv[1:]\n"
                "app_dir = a[a.index('--app-dir') + 1] if '--app-dir' in a else ''\n"
                "sys.path.insert(0, app_dir)\n"                       # what uvicorn.run() does
                "print('RUNNING', importlib.import_module('app.version').APP_VERSION)\n")
            argv, cwd, env = boot.child_command("9.9.7", "web", "8123")
            r = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
            self.assertIn("RUNNING 9.9.7", r.stdout, r.stderr)
            argv, cwd, env = boot.child_command("", "web", "8123")    # no release: the image's code
            self.assertIn(repr(str(boot.ROOT)), argv[-1])

    def test_a_release_writes_updates_where_the_launcher_reads_them(self):
        """2.4.5 ran from data/releases/2.4.5 and took that folder for the image and the data: an update sent from it
        was written to data/releases/2.4.5/data/..., which the launcher never reads (no error, no switch)."""
        with tempfile.TemporaryDirectory() as d:
            srv = Path(d) / "srv"
            rel = srv / "data" / "releases" / "2.4.5"
            for base, v in ((srv, "2.4.4"), (rel, "2.4.5")):
                (base / "app").mkdir(parents=True)
                shutil.copy(ROOT / "app" / "boot.py", base / "app" / "boot.py")
                (base / "app" / "__init__.py").write_text("")
                (base / "app" / "version.py").write_text(f'APP_VERSION = "{v}"\n')
            (rel / "data" / "releases").mkdir(parents=True)                    # the stray copy 2.4.5 made
            env = {k: v for k, v in os.environ.items() if k not in ("HUB_DATA_DIR", "HUB_IMAGE_ROOT")}
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import app.boot as b; "
                    "print(b.state_path()); print(b.read_version(b.ROOT)); print(len(b.stray_copies()))")
            out = []
            for where in (rel, srv):                                            # the running bot, the launcher
                out.append(subprocess.run([sys.executable, "-c", code, str(where)], cwd=str(srv), env=env,
                                          capture_output=True, text=True, check=True).stdout.split("\n"))
            self.assertEqual(out[0][0], out[1][0])                              # the same state file
            self.assertEqual(Path(out[0][0]), (srv / "data" / "releases" / "state.json").resolve())
            self.assertEqual(out[0][1], "2.4.4")                                # the image version, not itself
            self.assertEqual(out[0][2], "1")

    def test_old_launcher_is_detected_before_installing(self):
        with Env():
            hub, tg, exits = make_hub()
            self.assertTrue(hub.updater.launcher_ok())
            hub.updater.launcher_ok = lambda: False
            with self.assertRaisesRegex(UpdateError, "פעם אחת מהשרת"):
                asyncio.run(hub.updater.install(1, bot_zip("9.9.8")))

    def test_a_version_that_crashes_on_start_goes_back_and_keeps_the_reason(self):
        with Env() as data:
            make_release(data, "9.9.1", "import sys\nprint('Traceback (most recent call last):')\n"
                                        "print(\"ModuleNotFoundError: No module named 'zzz'\")\nsys.exit(3)\n")
            boot.save_state({"active": "9.9.1", "trial": "9.9.1", "previous": "", "announce": "9.9.1"})
            out = io.StringIO()
            boot.Launcher(mode="module:fakechild", trial=20, health=lambda v, t: False, out=out, sleep=lambda s: None,
                          max_restarts=1).run()
            st = boot.load_state()
            self.assertEqual((st["active"], st["trial"]), ("", ""))
            self.assertEqual(st["failed"]["version"], "9.9.1")
            self.assertIn("No module named 'zzz'", st["failed"]["log"])
            self.assertIn("קוד 3", st["failed"]["reason"])
            self.assertNotIn("announce", st)
            self.assertIn("חסרה חבילת Python בשם zzz", explain(st["failed"]["log"]))

    def test_a_healthy_version_is_confirmed_and_a_restart_request_starts_it_again(self):
        with Env() as data:
            make_release(data, "9.9.2", "import time, sys\ntime.sleep(1.5)\nsys.exit(75)\n")
            boot.save_state({"active": "9.9.2", "trial": "9.9.2", "previous": ""})
            out = io.StringIO()
            boot.Launcher(mode="module:fakechild", trial=20, health=lambda v, t: time.time() - t > 0.2, out=out,
                          sleep=lambda s: time.sleep(0.05), max_restarts=2).run()
            st = boot.load_state()
            self.assertEqual((st["active"], st["trial"]), ("9.9.2", ""))
            self.assertIn("9.9.2", st["confirmed"])
            self.assertEqual(out.getvalue().count("starting 9.9.2"), 2)

    def test_a_version_that_never_answers_is_stopped_after_the_trial(self):
        with Env() as data:
            make_release(data, "9.9.4", "import time\ntime.sleep(30)\n")
            make_release(data, "9.9.3", "import time\ntime.sleep(30)\n")
            boot.save_state({"active": "9.9.4", "trial": "9.9.4", "previous": "9.9.3"})
            t0 = time.time()
            boot.Launcher(mode="module:fakechild", trial=1, health=lambda v, t: False, out=io.StringIO(),
                          sleep=lambda s: time.sleep(0.05), max_restarts=1).run()
            self.assertLess(time.time() - t0, 15)
            st = boot.load_state()
            self.assertEqual(st["active"], "9.9.3")                                # back to the previous one
            self.assertIn("לא ענתה", st["failed"]["reason"])


# =============================================================================== the updater
def make_hub(**sk):
    s = Settings(bot_token="1:T", admin_ids={1}, allowed_ids={2}, secret_key="k", **sk)
    db = DB(":memory:")
    tg = FakeTG()
    hub = Hub(s, db, tg, AIRouter(db, "k", FakeClient([]), 5))
    hub.updater.check_modules = ("app.version", "app.boot", "app.updater")   # no FastAPI here
    hub.updater.exit_delay = 0.01
    exits = []
    hub.updater.exit_fn = lambda: exits.append(1)
    return hub, tg, exits


PASS_TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n"
FAIL_TEST = ("import unittest\nclass Broken(unittest.TestCase):\n    def test_money(self):\n        self.assertEqual(1, 2)\n")


class UpdaterTests(unittest.TestCase):
    def test_zip_checks(self):
        files, ignored = read_update(bot_zip("9.9.5"))
        self.assertIn("app/hub.py", files)
        self.assertIn("README.md", files)                 # 2.29.0: the guides come with an update from the bot too
        self.assertEqual(ignored, 0)
        bad = io.BytesIO()
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("../../etc/cron.d/x", "evil")
        with self.assertRaises(UpdateError):
            read_update(bad.getvalue())
        other = io.BytesIO()
        with zipfile.ZipFile(other, "w") as z:
            z.writestr("site/index.html", "<html>")
        with self.assertRaisesRegex(UpdateError, "לא נראה כמו zip של הבוט"):
            read_update(other.getvalue())
        with self.assertRaises(UpdateError):
            read_update(b"nope")

    def test_inspect_reports_version_direction_and_new_packages(self):
        hub, tg, exits = make_hub()
        info = hub.updater.inspect(bot_zip("9.9.5", patch={"requirements.txt": b"httpx==0.28.1\nnewpkg==1.0\n"}))
        self.assertEqual((info["version"], info["direction"]), ("9.9.5", "newer"))
        info = hub.updater.inspect(bot_zip(APP_VERSION))
        self.assertEqual(info["direction"], "same")

    def test_install_checks_runs_tests_and_switches(self):
        hub, tg, exits = make_hub()
        with Env() as data:
            steps = []

            async def go():
                async def progress(t):
                    steps.append(t)
                res = await hub.updater.install(5, data=bot_zip("9.9.6", tests={"test_ok.py": PASS_TEST}),
                                                progress=progress)
                await asyncio.sleep(0.1)
                return res
            res = run(go())
            self.assertEqual(res, {"ok": True, "version": "9.9.6"})
            self.assertEqual(exits, [1])
            self.assertTrue((data / "releases" / "9.9.6" / "app" / "hub.py").exists())
            self.assertFalse((data / "releases" / "9.9.6.new").exists())
            st = boot.load_state()
            self.assertEqual((st["active"], st["trial"], st["announce"], st["chat"]), ("9.9.6", "9.9.6", "9.9.6", 5))
            self.assertTrue(any("בדיקות" in s for s in steps))
            self.assertEqual(boot.pick(st, boot.read_version(boot.ROOT)), "9.9.6")

    def test_failing_tests_ask_first_and_broken_code_is_not_installed(self):
        hub, tg, exits = make_hub()
        with Env() as data:
            res = run(hub.updater.install(5, data=bot_zip("9.9.7", tests={"test_bad.py": FAIL_TEST})))
            self.assertTrue(res["tests_failed"])
            self.assertIn("test_money", res["summary"])
            self.assertEqual(exits, [])
            self.assertEqual(boot.load_state().get("active"), None)

            async def forced():
                r = await hub.updater.install(5, data=bot_zip("9.9.7", tests={"test_bad.py": FAIL_TEST}), force=True)
                await asyncio.sleep(0.1)
                return r
            self.assertTrue(run(forced())["ok"])
            self.assertEqual(exits, [1])
            broken = bot_zip("9.9.8", patch={"app/updater.py": b"def broken(:\n    pass\n"})
            with self.assertRaisesRegex(UpdateError, "שגיאת תחביר"):
                run(hub.updater.install(5, data=broken))
            self.assertFalse((data / "releases" / "9.9.8").exists())

    def test_refuses_without_the_launcher_and_older_than_the_image(self):
        hub, tg, exits = make_hub()
        with Env():
            with self.assertRaisesRegex(UpdateError, "פעם אחת מהשרת"):
                os.environ.pop("HUB_BOOT")
                run(hub.updater.install(5, data=bot_zip("9.9.9")))
            os.environ["HUB_BOOT"] = "1"
            with self.assertRaisesRegex(UpdateError, "ישנה מהגרסה"):
                run(hub.updater.install(5, data=bot_zip("0.0.1")))

    def test_reports_after_restart(self):
        hub, tg, exits = make_hub()
        with Env():
            boot.save_state({"active": "", "failed": {"version": "9.9.9", "reason": "התהליך נסגר עם קוד 1 לפני שעלה",
                                                      "log": "Traceback\n  File \"/srv/app/x.py\", line 3\nSyntaxError: bad",
                                                      "back_to": APP_VERSION, "reported": False}, "chat": 5})
            run(hub.updater.report_on_start(wait=0, rounds=1))
            self.assertIn("הגרסה 9.9.9 לא עלתה", tg.sent[-1][1])
            self.assertIn("שגיאת תחביר", tg.sent[-1][1])
            self.assertTrue(boot.load_state()["failed"]["reported"])
            run(hub.updater.report_on_start(wait=0, rounds=1))
            self.assertEqual(len(tg.sent), 1)                                      # only once
            boot.save_state({"active": APP_VERSION, "trial": "", "announce": APP_VERSION, "chat": 5,
                             "confirmed": {APP_VERSION: 1}})
            run(hub.updater.report_on_start(wait=0, rounds=1))
            self.assertIn(f"עודכן לגרסה {APP_VERSION}", tg.sent[-1][1])

    def test_rollback_to_the_previous_release(self):
        hub, tg, exits = make_hub()
        with Env() as data:
            make_release(data, "9.9.1", "")
            boot.save_state({"active": APP_VERSION, "previous": "9.9.1"})
            os.environ["HUB_CODE_VERSION"] = APP_VERSION
            s = hub.updater.status()
            self.assertTrue(s["can_go_back"])
            self.assertEqual(s["back_to"], "9.9.1")

            async def go():
                v = hub.updater.rollback(5)
                await asyncio.sleep(0.1)
                return v
            self.assertEqual(run(go()), "9.9.1")
            self.assertEqual(boot.load_state()["active"], "9.9.1")
            self.assertEqual(exits, [1])


class ChatUpdateTests(unittest.TestCase):
    def test_admin_sends_the_zip_and_gets_install_buttons(self):
        hub, tg, exits = make_hub()
        bot = Bot(hub)
        tg.downloads["u1"] = bot_zip("9.9.6")
        with Env():
            run(bot.handle({"update_id": 1, "message": {
                "message_id": 3, "chat": {"id": 1, "type": "private"}, "from": {"id": 1},
                "document": {"file_id": "u1", "file_name": "tg-free-hub (9.9.6).zip", "file_size": 1000}}}))
            text, kw = tg.sent[-1][1], tg.sent[-1][2]
            self.assertIn(f"{APP_VERSION} → 9.9.6", text)
            datas = [b["callback_data"] for row in kw["reply_markup"]["inline_keyboard"] for b in row]
            self.assertEqual(datas, ["up:go", "up:no"])
            self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM files")["c"], 0)  # not indexed as a library file
            # a regular user's zip is not an update
            n = len(tg.sent)
            run(bot.handle({"update_id": 2, "message": {
                "message_id": 4, "chat": {"id": 2, "type": "private"}, "from": {"id": 2},
                "document": {"file_id": "u1", "file_name": "tg-free-hub (9.9.6).zip", "file_size": 1000}}}))
            self.assertFalse(any("up:go" in json.dumps(k, ensure_ascii=False) for _c, _t, k in tg.sent[n:]))


if __name__ == "__main__":
    unittest.main()
