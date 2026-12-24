"""2.38.0: the backup goes to Telegram only — every day at 00:00 and from the panel at once, nothing kept on the server."""
import asyncio
import glob
import gzip
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("HUB_DISABLE_TTS", "1")
from tests import _httpx_stub  # noqa: E402,F401
from tests.test_features import AIRouter, FakeClient, ok, Settings, Hub, Jobs  # noqa: E402
from app.db import DB  # noqa: E402
from app import tgbackup  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def run(c):
    return asyncio.get_event_loop().run_until_complete(c) if False else asyncio.run(c)


class FakeTG:
    def __init__(self):
        self.msgs, self.files, self.edits, self.deleted = [], [], [], []
        self.n = 0

    async def send_message(self, chat, text, **kw):
        self.n += 1
        self.msgs.append((chat, text))
        return {"message_id": self.n, "chat": {"id": chat}}

    async def call(self, method, **p):
        if method == "editMessageText":
            self.edits.append(p["text"])
        elif method == "deleteMessage":
            self.deleted.append(p["message_id"])
        return True

    async def send_file_path(self, chat, path, caption="", as_video=False):
        self.files.append({"chat": chat, "name": os.path.basename(path), "data": Path(path).read_bytes(), "caption": caption})
        return {"message_id": 99}


def file_hub(d, **sk):
    s = Settings(bot_token="1:T", admin_ids={7, 3}, allowed_ids=set(), secret_key="k", tg_api_id=1, tg_api_hash="h", **sk)
    db = DB(os.path.join(d, "hub.db"))
    hub = Hub(s, db, FakeTG(), AIRouter(db, "k", FakeClient([("groq", [ok()])]), 5))
    hub.jobs = Jobs(hub)
    return hub


def fill(db, n=2000):
    db.x("CREATE TABLE IF NOT EXISTS bulk(id INTEGER PRIMARY KEY, t TEXT)")
    db.conn.executemany("INSERT INTO bulk(t) VALUES(?)", [(os.urandom(300).hex(),) for _ in range(n)])
    db.conn.commit()


class SendTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.hub = file_hub(self.d)
        self.tb = self.hub.tgbackup

    def files_left(self):
        return sorted(p for p in os.listdir(self.d) if not p.startswith("hub.db"))

    def test_small_backup_goes_whole_and_nothing_stays(self):
        self.hub.db.meta_set("probe", "שלום")
        self.assertTrue(run(self.tb.run(7, "בדיקה")))
        f = self.hub.tg.files[0]
        self.assertEqual(f["chat"], 7)
        self.assertTrue(f["name"].startswith("tg-free-hub-backup-") and f["name"].endswith(".db.gz"))
        raw = gzip.decompress(f["data"])
        self.assertEqual(raw[:15], b"SQLite format 3")
        p = os.path.join(self.d, "check.db")
        Path(p).write_bytes(raw)
        c = sqlite3.connect(p)
        self.assertEqual(c.execute("SELECT v FROM meta WHERE k='probe'").fetchone()[0], "שלום")   # the real data
        self.assertEqual(c.execute("PRAGMA quick_check").fetchone()[0], "ok")
        c.close()
        os.remove(p)
        self.assertIn("deploy/restore.sh", f["caption"])
        self.assertEqual(self.files_left(), [], "nothing kept on the server")
        self.assertTrue(self.hub.db.meta_get("last_backup"))
        self.assertTrue(self.hub.tg.deleted, "the progress message goes away when it is done")

    def test_big_backup_in_parts_without_mtproto(self):
        fill(self.hub.db, 3000)
        old = (tgbackup.BOT_API, tgbackup.SMALL_PART)
        tgbackup.BOT_API, tgbackup.SMALL_PART = 200_000, 150_000
        real = tgbackup.mtproto.configured
        tgbackup.mtproto.configured = lambda *a: False
        try:
            self.assertTrue(run(self.tb.run(7)))
        finally:
            tgbackup.BOT_API, tgbackup.SMALL_PART = old
            tgbackup.mtproto.configured = real
        parts = self.hub.tg.files
        self.assertGreater(len(parts), 1)
        self.assertTrue(all("חלק" in p["caption"] and "cat " in p["caption"] for p in parts))
        raw = gzip.decompress(b"".join(p["data"] for p in parts))       # joined: cat name.* > name
        self.assertEqual(raw[:15], b"SQLite format 3")
        self.assertEqual(self.files_left(), [])

    def test_big_backup_over_mtproto(self):
        fill(self.hub.db, 3000)
        sent = []

        async def send_big(api_id, api_hash, token, chat, path, caption="", as_video=False, topic=None, progress=None):
            if progress:
                await progress(5, 10)
            sent.append((chat, os.path.basename(path), os.path.getsize(path)))
            return {}
        old = (tgbackup.BOT_API, tgbackup.mtproto.configured, tgbackup.mtproto.send_big)
        tgbackup.BOT_API = 100_000
        tgbackup.mtproto.configured = lambda *a: True
        tgbackup.mtproto.send_big = send_big
        try:
            self.assertTrue(run(self.tb.run(7)))
        finally:
            tgbackup.BOT_API, tgbackup.mtproto.configured, tgbackup.mtproto.send_big = old
        self.assertEqual(len(sent), 1, "one file of up to 2GB")
        self.assertEqual(sent[0][0], 7)
        self.assertEqual(self.files_left(), [])

    def test_too_big_without_mtproto_is_told_and_cleaned(self):
        fill(self.hub.db, 3000)
        old = (tgbackup.BOT_API, tgbackup.SMALL_PART, tgbackup.MAX_SMALL_PARTS, tgbackup.mtproto.configured)
        tgbackup.BOT_API, tgbackup.SMALL_PART, tgbackup.MAX_SMALL_PARTS = 10_000, 10_000, 3
        tgbackup.mtproto.configured = lambda *a: False
        try:
            self.assertFalse(run(self.tb.run(7)))
        finally:
            tgbackup.BOT_API, tgbackup.SMALL_PART, tgbackup.MAX_SMALL_PARTS, tgbackup.mtproto.configured = old
        self.assertTrue(any("TG_API_ID" in e for e in self.hub.tg.edits))
        self.assertIn("TG_API_ID", self.hub.db.meta_get("tgbackup:error"))
        self.assertEqual(self.files_left(), [])

    def test_a_failed_send_leaves_nothing(self):
        async def boom(*a, **k):
            raise RuntimeError("Telegram down")
        self.hub.tg.send_file_path = boom
        self.assertFalse(run(self.tb.run(7)))
        self.assertTrue(any("Telegram down" in e for e in self.hub.tg.edits))
        self.assertEqual(self.files_left(), [])

    def test_one_at_a_time(self):
        async def two():
            a = asyncio.ensure_future(self.tb.run(7))
            await asyncio.sleep(0)
            b = await self.tb.run(7)
            return await a, b
        a, b = run(two())
        self.assertTrue(a)
        self.assertFalse(b)
        self.assertTrue(any("כבר נשלח" in t for _, t in self.hub.tg.msgs))

    def test_leftovers_of_a_stopped_backup_are_deleted(self):
        os.makedirs(os.path.join(self.d, ".tgbackup-123"))
        Path(self.d, ".tgbackup-123", "x.db.gz").write_bytes(b"x")
        self.assertEqual(self.tb.clean_leftovers(), 1)
        self.assertEqual(self.files_left(), [])


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.hub = file_hub(self.d)
        self.tb = self.hub.tgbackup

    def test_first_run_turns_daily_on_once(self):
        from app import features
        try:
            self.hub.core.reg.set_many(["daily_auto_backup"], "off", 0, force=True)
        except Exception:  # noqa: BLE001
            pass
        self.tb.first_run()
        self.assertTrue(features.on("daily_auto_backup"))
        self.assertEqual(self.hub.db.meta_get("tgbackup:init", ""), "2.38.0")
        self.hub.core.reg.set_many(["daily_auto_backup"], "off", 0, force=True)
        self.tb.first_run()                       # the second time it leaves the owner's choice alone
        self.assertFalse(features.on("daily_auto_backup"))

    def test_no_room_no_copy(self):
        from unittest import mock
        import collections
        hub = self.hub
        fill(hub.db, 50)
        du = collections.namedtuple("du", "total used free")
        with mock.patch("app.tgbackup.shutil.disk_usage", return_value=du(10, 10, 1000)):
            ok_ = asyncio.run(hub.tgbackup.run(3, "בדיקה"))
        self.assertFalse(ok_)
        self.assertIn("אין מספיק מקום", hub.db.meta_get("tgbackup:error", ""))
        self.assertEqual(glob.glob(os.path.join(self.d, ".tgbackup-*")), [])
        self.assertEqual(hub.tg.files, [])

    def test_copy_never_over_the_database(self):
        from app.tgbackup import make_copy
        db = os.path.join(self.d, "hub.db")
        with self.assertRaises(ValueError):
            make_copy(db, db)

    def il(self, h, m=0, day=20):
        try:
            from zoneinfo import ZoneInfo
            return datetime(2026, 12, day, h, m, tzinfo=ZoneInfo("Asia/Jerusalem"))
        except Exception:  # noqa: BLE001
            return datetime(2026, 12, day, h, m)

    def test_due_at_midnight_once_a_day_until_six(self):
        from app import features
        self.hub.core.reg.set_many(["daily_auto_backup"], "on", 1)
        self.assertTrue(features.on("daily_auto_backup"))
        self.assertTrue(self.tb.due(self.il(0, 0)))
        self.assertTrue(self.tb.due(self.il(5, 59)))
        self.assertFalse(self.tb.due(self.il(6, 1)), "not after 06:00")
        self.assertFalse(self.tb.due(self.il(23, 59, 19)), "not before midnight")
        self.hub.db.meta_set("tgbackup:day", "2026-12-20")
        self.assertFalse(self.tb.due(self.il(1)), "once a day")
        self.hub.db.meta_set("tgbackup:day", "")
        import time
        self.tb.last_try = time.time()
        self.assertFalse(self.tb.due(self.il(1)), "a failed one is tried again after 30 minutes")
        self.tb.last_try = 0
        self.hub.core.reg.set_many(["daily_auto_backup"], "off", 1)
        self.assertFalse(self.tb.due(self.il(1)), "the switch daily_auto_backup turns it off")

    def test_the_daily_one_goes_to_the_first_admin(self):
        self.assertEqual(self.tb.admin(), 3)

    def test_the_update_script_asks_and_reads_how_it_went(self):
        Path(self.d, ".backup-now").write_text("")
        run(self.tb.tick(1))
        self.assertFalse(os.path.exists(os.path.join(self.d, ".backup-now")))
        res = Path(self.d, ".backup-result").read_text(encoding="utf-8")
        self.assertTrue(res.startswith("ok "), res)
        self.assertEqual(self.hub.tg.files[0]["chat"], 3)
        self.assertIn("לפני עדכון", self.hub.tg.files[0]["caption"])
        os.remove(os.path.join(self.d, ".backup-result"))
        self.assertEqual(sorted(p for p in os.listdir(self.d) if not p.startswith("hub.db")), [])


class WiringTests(unittest.TestCase):
    def test_nothing_writes_backups_on_the_server_any_more(self):
        d = tempfile.mkdtemp()
        hub = file_hub(d)
        self.assertFalse(run(hub.admin.daily_backup(None)))
        self.assertFalse(os.path.exists(os.path.join(d, "backups", "daily-")), "no daily copy in data/backups")
        for f in ("deploy/update.sh", "deploy/docker-update.sh"):
            if not (ROOT / f).exists():              # an update from the bot installs no deploy/ (server only)
                continue
            s = (ROOT / f).read_text(encoding="utf-8")
            self.assertNotIn("src.backup(dst)", s, f)
            self.assertNotIn("code.tgz", s, f)
            self.assertIn(".backup-now", s, f)
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("_backup_loop", main)
        self.assertIn("hub.tgbackup.loop()", main)

    def test_restore_script_is_there(self):
        if not (ROOT / "deploy").is_dir():
            self.skipTest("an update from the bot installs no deploy/ (server only)")
        s = (ROOT / "deploy" / "restore.sh").read_text(encoding="utf-8")
        self.assertIn("quick_check", s)
        self.assertIn("before-restore", s)

    def test_panel_buttons_answer_at_once(self):
        d = tempfile.mkdtemp()
        hub = file_hub(d)
        from app.bot import Bot
        bot = Bot.__new__(Bot)
        bot.hub, bot.tg, bot.s = hub, hub.tg, hub.s

        async def go():
            first = await bot.send_backup(7)
            await asyncio.sleep(0)
            second = await bot.send_backup(7) if hub.tgbackup.lock.locked() else False
            while hub.tgbackup.lock.locked():
                await asyncio.sleep(0.05)
            return first, second
        bot._send = lambda chat, text, *a, **k: hub.tg.send_message(chat, text)
        first, second = run(go())
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(len(hub.tg.files), 1)


if __name__ == "__main__":
    unittest.main()
