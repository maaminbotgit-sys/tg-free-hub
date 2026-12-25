"""2.40.5: pictures are read from TMDB and never kept on the server, the old picture folder is deleted, the chatter of the
groups is cleaned (never what the catalog uses, never without a backup), and the database is compacted after it."""
import asyncio
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import features, slim as S  # noqa: E402
from app.db import DB  # noqa: E402
from app.images import ImagePool  # noqa: E402
from app.perf import INDEXES, Perf  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD = time.time() - 30 * 86400


def run(c):
    return asyncio.run(c)


class Client:
    def __init__(self, *answers):
        self.answers, self.urls = list(answers), []

    async def get(self, url, **kw):
        self.urls.append(url)
        code, body = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return types.SimpleNamespace(status_code=code, content=body, headers={"retry-after": "0.01"})


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name
        self.db = DB(os.path.join(self.d, "hub.db"))
        self.addCleanup(self.db.conn.close)
        self.on = {S.KEY: True, "image_pool": True}
        p = mock.patch.object(features, "on", lambda k, *a: self.on.get(k, False))
        p.start()
        self.addCleanup(p.stop)
        self.said, self.backups = [], []
        self.backup_ok = True

        async def say(t):
            self.said.append(t)

        async def backup(admin, why):
            self.backups.append(self.count())
            return self.backup_ok

        async def send(chat, t, *a, **k):
            self.said.append(t)
        self.hub = types.SimpleNamespace(db=self.db, s=types.SimpleNamespace(db_path=self.db.path),
                                         tg=types.SimpleNamespace(send_message=send),
                                         router=types.SimpleNamespace(client=Client((200, b"PIC"))),
                                         tgbackup=types.SimpleNamespace(lock=asyncio.Lock(), admin=lambda: 1, run=backup))
        self.hub.perf = Perf.__new__(Perf)
        self.hub.perf.hub, self.hub.perf.db = self.hub, self.db
        self.hub.perf._say = say
        self.slim = S.Slim(self.hub)

    def msg(self, mid, kind="text", text="שלום", sender=7, chat=-100, ts=OLD, reply=None):
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,reply_to,kind) VALUES(?,?,?,'',?,?,?,?)",
                  (chat, mid, ts, sender, text, reply, kind))

    def count(self):
        return self.db.one("SELECT COUNT(*) c FROM tg_messages")["c"]

    def ids(self, chat=-100):
        return [r["msg_id"] for r in self.db.q("SELECT msg_id FROM tg_messages WHERE chat_id=? ORDER BY msg_id", (chat,))]

    def read_all(self):
        self.db.meta_set("movies_rowid", str(self.db.one("SELECT MAX(rowid) m FROM tg_messages")["m"]))


class Pictures(Base):
    def test_read_from_tmdb_and_nothing_on_the_disk(self):
        im = ImagePool(self.hub)
        before = set(os.listdir(self.d))

        async def go():
            return await im.fetch("https://t/a.jpg"), await im.fetch("https://t/a.jpg")
        self.assertEqual(run(go()), (b"PIC", b"PIC"))
        self.assertEqual(len(self.hub.router.client.urls), 1)               # the second came from memory
        self.assertEqual(set(os.listdir(self.d)), before)

    def test_switch_off_keeps_nothing_in_memory(self):
        self.on["image_pool"] = False
        im = ImagePool(self.hub)
        run(im.fetch("https://t/a.jpg"))
        self.assertEqual((len(im._mem), im._mem_bytes), (0, 0))

    def test_memory_is_bounded(self):
        self.hub.router.client = Client((200, b"x" * 2**20))
        im = ImagePool(self.hub)

        async def go():
            for i in range(40):
                await im.fetch(f"https://t/{i}.jpg")
        run(go())
        self.assertLessEqual(im._mem_bytes, 24 * 2**20)
        self.assertEqual(im._mem_bytes, sum(len(b) for _t, b in im._mem.values()))

    def test_429_then_ok_and_404(self):
        self.hub.router.client = Client((429, b""), (200, b"OK"))
        im = ImagePool(self.hub)
        self.assertEqual(run(im.fetch("https://t/a.jpg")), b"OK")
        self.hub.router.client = Client((404, b"no"))
        self.assertIsNone(run(im.fetch("https://t/b.jpg")))
        self.assertIsNone(run(im.fetch("https://t/b.jpg")))
        self.assertEqual(len(self.hub.router.client.urls), 1)               # not asked again at once

    def test_old_folder_deleted_and_only_it(self):
        for d in ("imgcache", "banners", "releases"):
            os.makedirs(os.path.join(self.d, d))
            with open(os.path.join(self.d, d, "f"), "wb") as f:
                f.write(b"x" * 1000)
        r = run(self.slim.round())
        self.assertEqual(r["pictures"], 1000)
        self.assertFalse(os.path.exists(os.path.join(self.d, "imgcache")))
        self.assertTrue(os.path.exists(os.path.join(self.d, "banners", "f")))
        self.assertTrue(os.path.exists(os.path.join(self.d, "releases", "f")))
        self.assertTrue(os.path.exists(self.db.path))
        self.assertEqual(run(self.slim.round())["pictures"], 0)

    def test_banners_oldest_first(self):
        d = os.path.join(self.d, "banners")
        os.makedirs(d)
        for i in range(4):
            p = os.path.join(d, f"{i}.jpg")
            with open(p, "wb") as f:
                f.write(b"x" * 2**20)
            os.utime(p, (1000 + i, 1000 + i))
        self.assertEqual(self.slim.trim_banners(2), 2)
        self.assertEqual(sorted(os.listdir(d)), ["2.jpg", "3.jpg"])


class Chatter(Base):
    def fill(self):
        self.msg(1, sender=6)                                               # chatter
        self.msg(2, text="הסרט הבא")                                        # the same sender, right before a file
        self.msg(3, "video", "")
        self.msg(4, text="תודה", sender=8)
        self.msg(5, "photo", "פוסטר")
        self.msg(10, text="שם הסרט", sender=9)                              # a file answers it, far away
        self.msg(20, "file", "", reply=10)
        self.msg(30, text="https://t.me/abc")                               # auto_join has not read it
        self.msg(40, text="חדש", ts=time.time())                            # today's
        self.msg(41)                                                        # after it: next time
        self.msg(42, "video", "", sender=5)

    def test_keeps_what_is_used(self):
        self.fill()
        self.read_all()
        self.db.meta_set("last_backup", str(time.time()))
        r = run(self.slim.clean_chatter())
        self.assertEqual(self.ids(), [2, 3, 5, 10, 20, 30, 40, 41, 42])
        self.assertEqual(r["deleted"], 2)
        self.assertEqual(self.backups, [])

    def test_backup_first_or_nothing(self):
        self.fill()
        self.read_all()
        self.backup_ok = False
        r = run(self.slim.clean_chatter())
        self.assertEqual((r["why"], self.count(), len(self.backups)), ("backup", 11, 1))
        self.assertFalse(self.db.meta_get(S.DONE, ""))
        self.backup_ok = True
        run(self.slim.clean_chatter())
        self.assertEqual(self.backups[-1], 11)                              # sent before anything was deleted
        self.assertEqual(self.count(), 9)

    def test_only_what_the_catalog_read_and_never_the_newest(self):
        for i in range(1, 6):
            self.msg(i)
        self.assertEqual(run(self.slim.clean_chatter())["deleted"], 0)      # the catalog read nothing yet
        self.read_all()
        top = self.db.one("SELECT MAX(rowid) m FROM tg_messages")["m"]
        run(self.slim.clean_chatter())
        self.assertEqual(self.ids(), [5])
        self.msg(6, "video")
        self.assertGreater(self.db.one("SELECT rowid r FROM tg_messages WHERE msg_id=6")["r"], top)

    def test_switch_off(self):
        self.fill()
        self.read_all()
        self.on[S.KEY] = False
        run(self.slim.round())
        self.assertEqual(self.count(), 11)

    def test_batches_give_the_same_result(self):
        self.fill()
        self.read_all()
        with mock.patch.object(S, "ROWS", 1), mock.patch.object(S, "PAUSE", 0):
            run(self.slim.clean_chatter())
        self.assertEqual(self.ids(), [2, 3, 5, 10, 20, 30, 40, 41, 42])


class Compact(Base):
    def test_vacuum_waits_then_shrinks_and_keeps_row_numbers(self):
        for i in range(1, 20001):
            self.msg(i, "video" if i % 50 == 0 else "text", "מילים " * 30, sender=i % 50) if i % 1000 == 0 else None
        with self.db._lock:
            self.db.conn.executemany("INSERT OR IGNORE INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,kind) VALUES(-5,?,?,'',?,?,?)",
                                     [(i, OLD, i % 7, "מילים " * 30, "video" if i % 50 == 0 else "text") for i in range(1, 20001)])
            self.db.conn.commit()
        self.db.conn.execute("CREATE INDEX IF NOT EXISTS idx_tgmsg_chat ON tg_messages(chat_id, msg_id)")
        self.read_all()
        pf = self.hub.perf
        self.assertFalse(run(pf.db_upkeep(force=True))["vacuumed"])         # not before the cleaning
        size = pf._db_size()
        with mock.patch.object(S, "PAUSE", 0):
            run(self.slim.now(1))
        self.assertLess(pf._db_size(), size / 3)
        self.assertIn("✅", self.said[-1])
        names = {r["name"] for r in self.db.q("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertNotIn("idx_tgmsg_chat", names)
        self.assertIn("idx_tgm_doc", names)
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM tg_messages WHERE kind='video' AND chat_id=-5")["c"], 400)
        # the catalog goes on from a row number: a compaction must not renumber the rows
        self.assertEqual(self.db.one("SELECT MAX(rowid) m FROM tg_messages")["m"], int(self.db.meta_get("movies_rowid", "0")))
        c = sqlite3.connect(self.db.path)
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        c.close()

    def test_no_backup_message(self):
        self.msg(1), self.msg(2), self.msg(3, "video", sender=1)
        self.read_all()
        self.backup_ok = False
        run(self.slim.now(1))
        self.assertIn("בלי גיבוי לא מוחקים", self.said[-1])
        self.assertEqual(self.count(), 3)

    def test_report(self):
        self.assertIn("המשקל בשרת", self.slim.report())


class Wiring(unittest.TestCase):
    def test_everything_is_connected(self):
        def src(*p):
            with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
                return f.read()
        self.assertNotIn("prefetch", src("app", "v239.py"))
        self.assertIn("hub.slim.loop()", src("app", "main.py"))
        self.assertIn('"/slim"', src("app", "bot.py"))
        self.assertIn("/slim", src("MANUAL_HE.txt"))
        self.assertNotIn("idx_tgmsg_chat", [n for n, _s in INDEXES])


if __name__ == "__main__":
    unittest.main()
