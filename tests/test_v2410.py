"""2.41.0: the records of files that are already in a storage are deleted (their caption and size kept aside, or not),
exact twins of placed files leave the catalog, and adult titles live only in the adult vault: everything is sent there
first, and 5 minutes after a title is complete there it is removed from the private group, the main storage and the
database - its 18+ marks frozen so it can never come back as an ordinary title."""
import asyncio
import os
import sys
import time
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import vault as V  # noqa: E402
from app.movies import genres as G  # noqa: E402
from app.restrict import ADULT  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402

OLD = time.time() - 3600


def run(c):
    return asyncio.run(c)


class Base(unittest.TestCase):
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()
        self.addCleanup(self._gap.stop)
        self.hub = hub_with_vault()
        self.db, self.tg = self.hub.db, self.hub.tg
        self.said = []

        async def say(t):
            self.said.append(t)
        self.hub.perf._say = say
        self.hub.slim._backed_up = mock.AsyncMock(return_value=True)

    def msg(self, chat, mid, text="", kind="video", w=1920, h=1080, doc=0):
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,reply_to,kind,width,height,doc_id) "
                  "VALUES(?,?,?,'',5,?,NULL,?,?,?,?)", (chat, mid, OLD, text, kind, w, h, doc))

    def title(self, name, n=2, sizes=None, caption="", kind="movie"):
        mid, sids = add_title(self.db, name, kind, tuple((0, 0) for _ in range(n)))
        for i, sid in enumerate(sids):
            s = self.db.one("SELECT chat_id, msg_id FROM movie_sources WHERE id=?", (sid,))
            if sizes:
                self.db.x("UPDATE movie_sources SET size=? WHERE id=?", (sizes[i], sid))
            self.msg(s["chat_id"], s["msg_id"], caption or f"{name} caption {i}", doc=9000 + sid)
        return mid, sids

    def read_all(self):
        top = (self.db.one("SELECT MAX(msg_id) m FROM tg_messages WHERE chat_id=-1001")["m"] or 0) + 1000000
        self.msg(-1001, top, "the newest message", kind="text")                    # never deleted (the newest row)
        self.db.meta_set("movies_rowid", str(self.db.one("SELECT MAX(rowid) m FROM tg_messages")["m"]))

    def place(self, tkey, sid, mid, msg, added=OLD, chat=-1009):
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES(?,?,?,?,?,?,?)",
                  (tkey, sid, mid, mid, chat, msg, added))

    def row(self, sid):
        s = self.db.one("SELECT chat_id, msg_id FROM movie_sources WHERE id=?", (sid,))
        return self.db.one("SELECT * FROM tg_messages WHERE chat_id=? AND msg_id=?", (s["chat_id"], s["msg_id"]))


# ================================================================================================ placed files
class PlacedTests(Base):
    def test_record_deleted_details_kept(self):
        mid, sids = self.title("Film", sizes=(2000, 3000))
        self.place("v", sids[0], mid, 50)
        self.read_all()
        r = run(self.hub.placed.round())
        self.assertEqual(r["records"], 1)
        self.assertIsNone(self.row(sids[0]))
        self.assertIsNotNone(self.row(sids[1]))                                  # not in a storage: kept
        k = self.db.one("SELECT * FROM src_keep")
        self.assertEqual((k["cap"], k["w"], k["h"], k["doc"]), ("Film caption 0", 1920, 1080, 9000 + sids[0]))
        self.assertTrue(self.db.one("SELECT 1 FROM movie_sources WHERE id=?", (sids[0],)))   # the catalog keeps the copy
        self.assertTrue(self.db.meta_get("placed:first_done", ""))

    def test_captions_still_read_for_18_plus(self):
        mid, sids = self.title("Night", n=1, caption="סרט למבוגרים בלבד")
        self.place("o", sids[0], mid, 51)
        self.read_all()
        run(self.hub.placed.round())
        self.assertIsNone(self.row(sids[0]))
        f, _r = self.hub.restrict.flags_for(mid)
        self.assertTrue(f & ADULT)

    def test_exact_twin_leaves_the_catalog(self):
        mid, sids = self.title("Twin", n=3, sizes=(2000, 2000, 2500))
        self.place("v", sids[0], mid, 52)
        self.read_all()
        r = run(self.hub.placed.round())
        self.assertEqual(r["twins"], 1)
        self.assertFalse(self.db.one("SELECT 1 FROM movie_sources WHERE id=?", (sids[1],)))
        self.assertTrue(self.db.one("SELECT 1 FROM dup_gone WHERE ref=?", (f"g:-1001:{mid * 100 + 1}",)))
        self.assertIsNone(self.db.one("SELECT 1 FROM tg_messages WHERE chat_id=-1001 AND msg_id=?", (mid * 100 + 1,)))
        self.assertTrue(self.db.one("SELECT 1 FROM movie_sources WHERE id=?", (sids[2],)))   # another size: a real copy
        self.assertTrue(self.db.one("SELECT 1 FROM movie_sources WHERE id=?", (sids[0],)))

    def test_never_without_a_backup(self):
        mid, sids = self.title("Film", n=1)
        self.place("v", sids[0], mid, 50)
        self.read_all()
        self.hub.slim._backed_up = mock.AsyncMock(return_value=False)
        r = run(self.hub.placed.round())
        self.assertEqual(r["why"], "backup")
        self.assertIsNotNone(self.row(sids[0]))
        self.assertTrue(any("גיבוי" in t for t in self.said))

    def test_never_unread_or_newest_rows(self):
        mid, sids = self.title("Film", n=2, sizes=(1, 2))
        self.place("v", sids[0], mid, 50)
        self.place("v", sids[1], mid, 51)
        self.db.meta_set("movies_rowid", "1")                                     # the catalog read only the first row
        run(self.hub.placed.round())
        self.assertIsNone(self.row(sids[0]))
        self.assertIsNotNone(self.row(sids[1]))                                  # unread (and the newest)

    def test_details_off_freezes_and_keeps_quality(self):
        mid, sids = self.title("Night", n=1, caption="xxx")
        self.db.x("UPDATE movie_sources SET quality='480p' WHERE id=?", (sids[0],))
        self.hub.restrict.refresh([mid])
        self.place("o", sids[0], mid, 51)
        self.read_all()
        run(self.hub.placed.round())
        n = self.hub.placed.set_details(False)
        self.assertEqual(n, 1)
        k = self.db.one("SELECT * FROM src_keep")
        self.assertEqual((k["cap"], k["w"], k["h"]), ("", 0, 0))
        self.assertTrue(self.db.one("SELECT rsticky FROM movies WHERE id=?", (mid,))["rsticky"] & ADULT)
        self.assertTrue(self.hub.restrict.flags_for(mid)[0] & ADULT)               # frozen: still 18+
        self.assertEqual(self.db.one("SELECT quality FROM movie_sources WHERE id=?", (sids[0],))["quality"], "1080p")

    def test_group_health_counts_placed_files(self):
        mid, sids = self.title("Film", n=1)
        self.place("v", sids[0], mid, 50)
        self.read_all()
        before = self.hub.groups.health(-1001)["files"] if hasattr(self.hub, "groups") else None
        run(self.hub.placed.round())
        if before is not None:
            self.assertEqual(self.hub.groups.health(-1001)["files"], before)


# ================================================================================================ the adult vault
class AdultMoveTests(Base):
    def setUp(self):
        super().setUp()
        self.db.x("INSERT INTO adult_vault(chat_id,chat_type,title,topics,created_at) VALUES(-3003,'supergroup','18',?,?)",
                  ("{}", time.time()))
        self.db.meta_set("owner_vault", '{"chat_id": -2002, "title": "private", "topics": {}}')
        self.am = self.hub.adultmove
        self.dd_deleted = []
        orig = self.hub.dedupe.delete

        async def delete(chat, ids):
            self.dd_deleted.append((chat, sorted(ids)))
            return await orig(chat, ids)
        self.hub.dedupe.delete = delete

    def adult(self, name="Hot", n=1):
        mid, sids = self.title(name, n=n, sizes=tuple(1000 + i for i in range(n)), caption="xxx")
        # 2.51.6: a real adult title (TMDB's adult flag, already checked), so no round decides it is not adult after all
        self.db.x("UPDATE movies SET tmdb_id=? WHERE id=?", (800000 + mid, mid))
        self.db.x("INSERT OR REPLACE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated) VALUES(?,'movie','',1,0,'x')",
                  (800000 + mid,))
        self.db.x("INSERT OR REPLACE INTO adult_checked(movie_id, at, flag, ok) VALUES(?,?,1,1)", (mid, time.time()))
        for g in {G.ADULT_PARENT, max(G.ADULT_IDS)}:
            self.db.x("INSERT OR IGNORE INTO movie_genres(movie_id,genre) VALUES(?,?)", (mid, g))
        self.hub.restrict.refresh([mid])
        return mid, sids

    def test_everything_queued_for_the_adult_vault_first(self):
        mid, _ = self.adult()
        self.assertTrue(self.hub.vault_posts.wants(self.hub.vault_posts.target("a"), mid))
        self.assertGreaterEqual(self.am.fill(force=True), 1)
        self.assertEqual(self.db.one("SELECT prio FROM vp_queue WHERE tkey='a' AND movie_id=?", (mid,))["prio"], 1)

    def test_removed_everywhere_else_5_minutes_after_complete(self):
        mid, sids = self.adult(n=2)
        self.place("o", sids[0], mid, 70, chat=-2002)                             # an old copy in the private group
        self.db.x("INSERT INTO vp_posts(tkey,movie_id,chat_id,post_id,toc_id,updated) VALUES('o',?,-2002,69,0,?)", (mid, OLD))
        self.place("a", sids[0], mid, 80, chat=-3003, added=time.time() - 400)
        self.place("a", sids[1], mid, 81, chat=-3003, added=time.time() - 400)
        self.read_all()
        self.assertEqual(self.am.candidates(), [mid])
        r = run(self.am.round())
        self.assertEqual(r["titles"], 1)
        self.assertIn((-2002, [69, 70]), self.dd_deleted)                         # post + file in the private group
        self.assertFalse(self.db.one("SELECT 1 FROM vp_files WHERE tkey='o' AND movie_id=?", (mid,)))
        self.assertFalse(self.db.one("SELECT 1 FROM vp_posts WHERE tkey='o' AND movie_id=?", (mid,)))
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM vp_files WHERE tkey='a'")["c"], 2)   # the adult vault keeps it
        self.assertIsNone(self.row(sids[0]))                                     # records gone, nothing kept aside
        self.assertIsNone(self.row(sids[1]))
        self.assertFalse(self.db.one("SELECT 1 FROM src_keep"))
        self.assertTrue(self.hub.adult.is_adult(mid))
        self.db.x("DELETE FROM movie_genres WHERE movie_id=?", (mid,))            # even if its genres were lost
        self.assertTrue(self.hub.adult.is_adult(mid))
        self.assertFalse(self.hub.vault_posts.wants(self.hub.vault_posts.target("v"), mid))
        self.assertTrue(self.hub.restrict.flags_for(mid)[0] & ADULT)
        self.assertTrue(any("קבוצת המבוגרים" in t for t in self.said))

    def test_not_before_5_minutes_or_while_incomplete(self):
        mid, sids = self.adult(n=2)
        self.place("o", sids[0], mid, 70, chat=-2002)
        self.place("a", sids[0], mid, 80, chat=-3003, added=time.time() - 60)      # a minute ago
        self.read_all()
        self.assertEqual(self.am.candidates(), [])
        self.db.x("UPDATE vp_files SET added=? WHERE tkey='a'", (time.time() - 400,))
        self.assertEqual(self.am.candidates(), [])                               # the second file is not there yet
        self.place("a", sids[1], mid, 81, chat=-3003, added=time.time() - 400)
        self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added) VALUES('a',?,1,?)", (mid, time.time()))
        self.assertEqual(self.am.candidates(), [])                               # still in the adult vault's queue
        self.db.x("DELETE FROM vp_queue")
        self.assertEqual(self.am.candidates(), [mid])

    def test_new_file_of_a_moved_title(self):
        mid, sids = self.adult(n=1)
        self.place("a", sids[0], mid, 80, chat=-3003, added=time.time() - 400)
        self.read_all()
        run(self.am.round())
        self.assertEqual(self.am.candidates(), [])                               # nothing left elsewhere
        sid2 = self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,name,size,ts) VALUES(?,?,?,?,?,?,?,?)",
                         (mid, "g:-1001:555", "grp", -1001, 555, "Hot.2.mkv", 5000, time.time()))
        self.msg(-1001, 555, "xxx new")
        self.read_all()
        self.place("a", sid2, mid, 82, chat=-3003, added=time.time() - 60)
        self.assertEqual(self.am.candidates(), [])                               # not before 5 minutes
        self.db.x("UPDATE vp_files SET added=? WHERE source_id=?", (time.time() - 400, sid2))
        self.assertEqual(self.am.candidates(), [mid])
        run(self.am.round())
        self.assertIsNone(self.row(sid2))

    def test_ordinary_titles_untouched(self):
        mid, sids = self.title("Family", n=1)
        self.place("v", sids[0], mid, 50)
        self.read_all()
        run(self.am.round())
        self.assertTrue(self.db.one("SELECT 1 FROM vp_files WHERE tkey='v' AND movie_id=?", (mid,)))
        self.assertFalse(self.dd_deleted)


# ================================================================================================ /slim and the switches
class SlimTests(Base):
    def test_report_lines(self):
        txt = self.hub.slim.report()
        self.assertIn("קבצים שכבר במחסן", txt)
        self.assertIn("סרטי מבוגרים", txt)
        self.assertIn("/slim details off", txt)

    def test_switches(self):
        from app import features, newdefaults
        self.assertEqual(newdefaults.V2410_NEW, ["placed_records_cleanup", "adult_move_purge"])
        for k in newdefaults.V2410_NEW:
            self.assertIn(k, features.LIVE)
            self.assertIn(k, features.CATALOG)


if __name__ == "__main__":
    unittest.main()
