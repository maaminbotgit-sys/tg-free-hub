"""Version 2.3.0: the bot saves its own code to a GitHub repo (separate account) after every update."""
import asyncio
import io
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault("HUB_DISABLE_TTS", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import boot  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.selfsync import SyncError, changelog_section, excluded, git_blob_sha  # noqa: E402
from app.version import APP_VERSION  # noqa: E402
from tests.fake_github import FakeGitHub  # noqa: E402
from tests.test_update import Env, make_hub  # noqa: E402

TOKEN2 = "ghp_" + "a" * 36           # the fake GitHub accepts only this token


def run(c):
    return asyncio.run(c)


def code_tree(base: Path, extra: dict | None = None) -> None:
    files = {
        "app/version.py": f'APP_VERSION = "{APP_VERSION}"\n',
        "app/hub.py": "x = 1\n",
        "web/index.html": "<html></html>",
        "README.md": "# bot\n",
        "CHANGELOG_HE.md": f"# מה חדש\n\n## {APP_VERSION}\n- דבר חדש\n- עוד דבר\n\n## 0.0.1\n- ישן\n",
        ".env.example": "BOT_TOKEN=123456:ABC-from-BotFather\n",
        ".env": "BOT_TOKEN=real\n",
        ".env.docker": "PUBLIC_URL=x\n",
        "data/hub.db": "db",
        "data/releases/x/app.py": "x",
        ".github/workflows/tests.yml": "on: push",
        "app/__pycache__/x.cpython-312.pyc": "junk",
        "secret.session": "s",
        **(extra or {}),
    }
    for p, body in files.items():
        f = base / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body) if isinstance(body, str) else f.write_bytes(body)


def hub_with_github():
    hub, tg, exits = make_hub()
    gh = FakeGitHub(login="botcode")
    hub.selfsync._http = gh
    return hub, tg, gh


class RulesTests(unittest.TestCase):
    def test_what_is_never_sent(self):
        for p in (".env", ".env.docker", "prod.env", "data/hub.db", "x/data/a.txt", ".github/workflows/tests.yml",
                  "a.session", "app/__pycache__/m.pyc", "backup.zip", "keys/release.p12", ".git/config"):
            self.assertTrue(excluded(p), p)
        for p in (".env.example", "app/hub.py", "web/apk.html", "Dockerfile", "deploy/docker-update.sh", ".dockerignore"):
            self.assertFalse(excluded(p), p)
        self.assertEqual(git_blob_sha(b"hello\n"), "ce013625030ba8dba906f756967f9e9ca394464a")   # same as git
        self.assertEqual(changelog_section("## 2.0.0\n- a\n## 1.0.0\n- b", "2.0.0"), "- a")


class PushTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        code_tree(self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_connect_push_tag_release_and_nothing_secret(self):
        hub, tg, gh = hub_with_github()
        hub.selfsync.root = self.dir
        with self.assertRaises(SyncError):
            run(hub.selfsync.connect("nope"))
        self.assertEqual(run(hub.selfsync.connect(TOKEN2)), "botcode")
        self.assertNotIn(TOKEN2, hub.db.meta_get("selfsync_token"))
        self.assertTrue(hub.selfsync.due())
        r = run(hub.selfsync.push())
        full = "botcode/tg-free-hub"
        self.assertEqual(r["repo"], full)
        self.assertTrue(gh.repos[full]["private"])
        files = gh.files(full)
        for p in ("app/version.py", "app/hub.py", "web/index.html", ".env.example", "CHANGELOG_HE.md"):
            self.assertIn(p, files)
        for p in (".env", ".env.docker", "data/hub.db", ".github/workflows/tests.yml", "secret.session"):
            self.assertNotIn(p, files)
        self.assertNotIn("README.md init", files["README.md"].decode())
        self.assertIn(f"v{APP_VERSION}", gh.repos[full]["tags"])
        rel = gh.repos[full]["releases"][f"v{APP_VERSION}"]
        self.assertIn("דבר חדש", rel["body"])
        self.assertNotIn("ישן", rel["body"])
        self.assertFalse(hub.selfsync.due())
        # the same code again: no new commit
        head = gh.repos[full]["head"]
        r2 = run(hub.selfsync.push())
        self.assertEqual((r2["changed"], r2["deleted"]), (0, 0))
        self.assertEqual(gh.repos[full]["head"], head)
        # a changed file and a removed one; a workflow someone added on GitHub stays
        (self.dir / "app" / "hub.py").write_text("x = 2\n")
        (self.dir / "README.md").unlink()
        gh.repos[full]["head"] = gh.commit_direct(full, {".github/workflows/mine.yml": b"on: push"})
        r3 = run(hub.selfsync.push())
        self.assertEqual((r3["changed"], r3["deleted"]), (1, 1))
        files = gh.files(full)
        self.assertEqual(files["app/hub.py"], b"x = 2\n")
        self.assertNotIn("README.md", files)
        self.assertIn(".github/workflows/mine.yml", files)

    def test_a_real_secret_inside_a_file_stops_everything(self):
        hub, tg, gh = hub_with_github()
        hub.s.bot_token = "123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        code_tree(self.dir, {"app/config_dump.py": f"TOKEN = '{hub.s.bot_token}'\n"})
        hub.selfsync.root = self.dir
        run(hub.selfsync.connect(TOKEN2))
        with self.assertRaisesRegex(SyncError, "app/config_dump.py"):
            run(hub.selfsync.push())
        self.assertNotIn("botcode/tg-free-hub", gh.repos)
        self.assertIn("סוד", hub.selfsync.status()["error"])

    def test_after_an_update_once_and_not_during_the_trial(self):
        hub, tg, gh = hub_with_github()
        hub.selfsync.root = self.dir
        self.assertIsNone(run(hub.selfsync.run_once()))                  # not connected: nothing
        run(hub.selfsync.connect(TOKEN2))
        with Env():
            boot.save_state({"active": APP_VERSION, "trial": APP_VERSION})
            self.assertFalse(hub.selfsync.due())                         # still on trial
            boot.save_state({"active": APP_VERSION, "trial": ""})
            r = run(hub.selfsync.run_once())
        self.assertEqual(r["repo"], "botcode/tg-free-hub")
        self.assertIn("נשמר ב-GitHub", tg.sent[-1][1])
        n = len(tg.sent)
        self.assertIsNone(run(hub.selfsync.run_once()))                  # this version is already saved
        self.assertEqual(len(tg.sent), n)

    def test_failure_is_reported_once_and_retried_later(self):
        hub, tg, gh = hub_with_github()
        hub.selfsync.root = self.dir
        run(hub.selfsync.connect(TOKEN2))
        hub.db.meta_set("selfsync_token", hub.db.meta_get("selfsync_token"))
        from app.security import encrypt
        hub.db.meta_set("selfsync_token", encrypt(hub.s.secret_key, "ghp_" + "z" * 36))   # GitHub will refuse it
        r = run(hub.selfsync.run_once())
        self.assertIn("error", r)
        self.assertIn("לא הצלחתי לשמור", tg.sent[-1][1])
        n = len(tg.sent)
        run(hub.selfsync.run_once())
        self.assertEqual(len(tg.sent), n)                                # told only once
        self.assertTrue(hub.selfsync.due())                              # but it keeps trying

    def test_code_of_an_update_installed_from_the_chat_comes_from_its_zip(self):
        hub, tg, gh = hub_with_github()
        run(hub.selfsync.connect(TOKEN2))
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("tg-free-hub/app/version.py", f'APP_VERSION = "{APP_VERSION}"\n')
            z.writestr("tg-free-hub/deploy/docker-update.sh", "echo hi\n")
            z.writestr("tg-free-hub/.env", "SECRET=1\n")
        with Env() as data:
            rel = data / "releases" / APP_VERSION
            (rel / "app").mkdir(parents=True)
            (rel / "app" / "version.py").write_text(f'APP_VERSION = "{APP_VERSION}"\n')
            (rel / "source.zip").write_bytes(b.getvalue())
            boot.save_state({"active": APP_VERSION})
            os.environ["HUB_CODE_VERSION"] = APP_VERSION
            files, where = hub.selfsync.source_files()
        self.assertEqual(set(files), {"app/version.py", "deploy/docker-update.sh"})
        self.assertEqual(where, "עדכון שהותקן מהבוט")


class ChatTests(unittest.TestCase):
    def test_coderepo_command_hides_the_token_and_saves(self):
        hub, tg, gh = hub_with_github()
        d = Path(tempfile.mkdtemp())
        code_tree(d)
        hub.selfsync.root = d
        bot = Bot(hub)

        async def go(*updates):
            for u in updates:
                await bot.handle(u)
                if bot.coderepo_ui._tasks:
                    await asyncio.gather(*list(bot.coderepo_ui._tasks))

        def msg(text, mid=9):
            return {"update_id": 1, "message": {"message_id": mid, "chat": {"id": 1, "type": "private"},
                                                "from": {"id": 1}, "text": text}}
        run(go(msg("/coderepo")))
        self.assertIn("ההרשאה repo", tg.sent[-1][1])
        run(go(msg(f"/coderepo {TOKEN2}", mid=44)))
        self.assertIn(("deleteMessage", {"chat_id": 1, "message_id": 44}), tg.calls)
        self.assertIn("💾 נשמר: botcode/tg-free-hub", tg.sent[-1][1])
        run(go(msg("/coderepo repo my-bot-code")))
        run(go({"update_id": 2, "callback_query": {"id": "q", "from": {"id": 1}, "data": "cr:now",
                                                   "message": {"message_id": 3, "chat": {"id": 1}}}}))
        self.assertIn("botcode/my-bot-code", gh.repos)
        # regular users cannot use it
        n = len(tg.sent)
        run(go({"update_id": 3, "message": {"message_id": 5, "chat": {"id": 2, "type": "private"}, "from": {"id": 2},
                                            "text": "/coderepo"}}))
        self.assertNotIn("botcode", tg.sent[-1][1])
        self.assertEqual(len(tg.sent), n + 1)
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
