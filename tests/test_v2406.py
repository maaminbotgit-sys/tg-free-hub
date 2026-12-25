"""2.40.6: a big catalog never freezes the bot - twins are looked up by size and id, a "title" of thousands of files is
left out of the storage, long work runs in threads, and an upload that got stuck is noticed and sent again."""
import asyncio
import os
import random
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
from app import dup_ident as D  # noqa: E402
from app import features, tgbackup, vault as V, vault_posts as VP  # noqa: E402
from app.media import mtproto  # noqa: E402
from app.tguser import store  # noqa: E402
from app.tguser.history import GroupMessage  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(V, "SEND_GAP", 0)
        p.start()
        self.addCleanup(p.stop)
        self.hub = hub_with_vault()
        self.db, self.vp = self.hub.db, self.hub.vault_posts


class Twins(unittest.TestCase):
    def test_pool_gives_the_same_answers_as_the_full_comparison(self):
        rnd = random.Random(4)
        for _round in range(60):
            files = [{"id": i, "movie_id": rnd.choice((1, 1, 2)), "name": rnd.choice(("", "Dune 2021.mkv", "dune.2021.mp4", "video.mp4", "Other film.mkv")),
                      "size": rnd.choice((0, 10**6, 5 * 10**8, 6 * 10**8)), "duration": rnd.choice((0, 100, 101, 500)),
                      "season": 0, "episode": rnd.choice((0, 0, 1, 2)), "part": 0, "doc": rnd.choice((0, 0, 0, 7, 8)), "uid": ""}
                     for i in range(40)]
            keep, pool = [], D.Pool([])
            for f in files:
                a, b = D.twin_of(f, keep), pool.twin_of(f)
                self.assertEqual((a[0] and a[0]["id"], a[1]), (b[0] and b[0]["id"], b[1]))
                if a[0] is None:
                    keep.append(f)
                    pool.add(f)

    def test_many_files_are_quick(self):
        pool = D.Pool([])
        t0 = time.time()
        for i in range(60000):
            f = {"id": i, "movie_id": 1, "name": f"x {i}", "size": 10**8 + i, "episode": 0}
            self.assertIsNone(pool.twin_of(f)[0])
            pool.add(f)
        self.assertLess(time.time() - t0, 15)


class Huge(Base):
    def test_huge_title_is_not_sent_and_does_not_loop(self):
        mid, _s = add_title(self.db, "סרט", eps=[(0, 0)] * 6)
        ok, _s = add_title(self.db, "Dune")
        with mock.patch.dict(VP.HUGE, {"movie": 5}):
            self.assertTrue(self.vp.huge(mid))
            self.assertFalse(self.vp.huge(ok))
            self.assertEqual(run(self.vp.place_title("v", mid)), 0)
            self.assertIsNone(self.db.one("SELECT 1 FROM vp_posts WHERE movie_id=?", (mid,)))
            self.assertEqual(run(self.vp.place_title("v", ok)), 1)
            self.db.x("INSERT INTO vp_posts(tkey,movie_id,chat_id,thread,post_id,toc_id,sig,updated) VALUES('v',?,-1009,10,55,0,'text',?)",
                      (mid, time.time()))
            rl, t = self.hub.relayout, self.vp.target("v")
            self.assertFalse(run(rl.rebuild(t, mid)))
            self.assertNotIn(mid, rl._next_old("v", 10))                    # not asked again and again
            self.assertIsNotNone(self.db.one("SELECT 1 FROM vp_posts WHERE movie_id=?", (mid,)))      # left as it is
        self.assertEqual(VP.HUGE["movie"], 2000)

    def test_the_admin_is_told_once(self):
        mid, _s = add_title(self.db, "סרט")
        self.db.x("UPDATE movies SET n_sources=404835 WHERE id=?", (mid,))
        said = []
        self.hub.perf._say = mock.AsyncMock(side_effect=lambda t: said.append(t))
        run(self.hub.slim.tell_huge())
        run(self.hub.slim.tell_huge())
        self.assertEqual(len(said), 1)
        self.assertIn("404,835", said[0])

    def test_a_long_title_is_worked_out_in_a_thread_with_the_same_result(self):
        mid, sids = add_title(self.db, "Long", kind="series", eps=[(1, i + 1) for i in range(30)])
        with mock.patch.object(VP, "INLINE", 5), mock.patch.object(asyncio, "to_thread", wraps=asyncio.to_thread) as th:
            self.assertEqual(run(self.vp.place_title("v", mid)), 30)
        self.assertTrue(any(c.args[0] == self.vp._plan for c in th.call_args_list))
        self.assertEqual({r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files")}, set(sids))
        self.assertEqual(self.vp.in_v_among(sids[:3] + [999]), set(sids[:3]))

    def test_storage_questions_use_an_index(self):
        for q in ("SELECT source_id FROM vp_files WHERE tkey='v' AND post=5", "SELECT 1 FROM vp_files WHERE chat_id=1 AND msg_id>5"):
            plan = " ".join(r[3] for r in self.db.conn.execute("EXPLAIN QUERY PLAN " + q))
            self.assertIn("idx_vpf_", plan)


class Live(Base):
    def test_group_total_without_counting(self):
        def m(i):
            return GroupMessage(id=i, date="", ts=1.0, sender_id=1, sender_name="", text="x")
        store.upsert_group(self.db, -5, "g")
        self.assertEqual(store.insert_batch(self.db, -5, [m(1), m(2)]), 2)
        self.assertEqual(store.insert_batch(self.db, -5, [m(2), m(3)]), 1)
        self.assertEqual(store.group(self.db, -5)["total"], 3)


class Upload(unittest.TestCase):
    def tearDown(self):
        mtproto.install()

    def client(self, plan):
        class C:
            tries = 0

            async def start(self, **k):
                return self

            async def disconnect(self):
                pass

            async def get_input_entity(self, c):
                return c

            async def send_file(self, ent, path, progress_callback=None, **k):
                C.tries += 1
                if plan[min(C.tries, len(plan)) - 1] == "stuck":
                    await asyncio.sleep(3600)
                for i in range(5):
                    await progress_callback(i, 5)
                    await asyncio.sleep(0.02)
                return types.SimpleNamespace(id=9, file=None, media=None)
        mtproto.install(lambda _s: C())
        return C

    def test_stuck_upload_ends_and_a_slow_one_does_not(self):
        with tempfile.NamedTemporaryFile() as f, mock.patch.multiple(mtproto, STALL_TICKS=5, TICK=0.01):
            self.client(["stuck"])
            with self.assertRaises(TimeoutError):
                run(mtproto.send_big(1, "h", "t", 5, f.name))
            self.client(["ok"])
            self.assertEqual(run(mtproto.send_big(1, "h", "t", 5, f.name))["message_id"], 9)

    def test_backup_is_sent_again(self):
        hub = hub_with_vault()
        with tempfile.TemporaryDirectory() as d:
            from app.db import DB
            hub.db = db = DB(os.path.join(d, "hub.db"))
            hub.s.tg_api_id, hub.s.tg_api_hash = 1, "h"
            c = self.client(["stuck", "ok"])
            with mock.patch.multiple(mtproto, STALL_TICKS=5, TICK=0.01), mock.patch.object(tgbackup, "BOT_API", 0), \
                    mock.patch.object(mtproto, "configured", return_value=True):
                self.assertTrue(run(tgbackup.TgBackup(hub).run(1)))
            self.assertEqual(c.tries, 2)
            self.assertTrue(db.meta_get("last_backup", ""))
            db.conn.close()


class SlimOrder(Base):
    def test_a_fresh_backup_does_not_wait_for_a_stuck_one(self):
        self.db.path = "/nowhere/x.db"
        self.db.meta_set("last_backup", str(time.time()))

        async def go():
            await self.hub.tgbackup.lock.acquire()
            return await asyncio.wait_for(self.hub.slim._backed_up(), 1)
        self.assertTrue(run(go()))


if __name__ == "__main__":
    unittest.main()
