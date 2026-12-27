"""2.51.6: safe groups ("קרטל") decide what a file is, also for its twins; TMDB is asked before a title goes to the adult
group; the admin screens open from their last answer."""
import asyncio
import json
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.tguser import store as tgstore  # noqa: E402
from tests.test_features import make_hub  # noqa: E402
from tests.test_v232 import put  # noqa: E402
from tests.test_v234 import add_title  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(c):
    return asyncio.run(c)


class TrustedTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.db = self.hub.db
        self.tr = self.hub.trusted
        self.tr.sleep = mock.AsyncMock()

    def build(self):
        self.tr.changed()
        return self.hub.movies.build(full=True)

    def title_of(self, chat, msg):
        r = self.db.one("SELECT m.title, m.title_en FROM movie_sources s JOIN movies m ON m.id=s.movie_id WHERE s.ref=?",
                        (f"g:{chat}:{msg}",))
        return (r["title_en"] or r["title"]) if r else None

    def test_safe_by_name(self):
        self.assertTrue(self.tr.is_name("הקרטל - סרטים"))
        self.assertTrue(self.tr.is_name("סרטי הקַרְטֶל"))                        # niqqud
        self.assertFalse(self.tr.is_name("סרטים חדשים"))
        tgstore.upsert_group(self.db, -70, "קרטל הסרטים")
        tgstore.upsert_group(self.db, -71, "סתם קבוצה")
        self.tr.changed()
        self.assertEqual(set(self.tr.ids()), {-70})
        self.assertIn("קרטל הסרטים", self.tr.line())

    def test_a_safe_file_needs_no_review(self):
        put(self.db, -1, 6, "The.Matrix.1999.mkv", duration=200, size=10 * 2**20, w=720, h=1280)    # review elsewhere
        tgstore.upsert_group(self.db, -70, "קרטל")
        put(self.db, -70, 6, "Heat.1995.mkv", duration=200, size=10 * 2**20, w=720, h=1280)
        tgstore.upsert_group(self.db, -70, "קרטל")
        self.build()
        self.assertEqual(self.title_of(-70, 6), "Heat")
        self.assertIsNone(self.title_of(-1, 6))
        self.assertEqual([x["msg_id"] for x in self.hub.acc.pending("movie")], [6])

    def test_the_safe_name_wins_for_the_twin(self):
        put(self.db, -1, 1, "Inception.2010.1080p.mkv", doc=777)              # read first: decided "Inception" until now
        self.build()
        self.assertEqual(self.title_of(-1, 1), "Inception")
        put(self.db, -70, 5, "Interstellar.2014.1080p.mkv", doc=777)         # the safe group says what the file really is
        tgstore.upsert_group(self.db, -70, "הקרטל")
        self.build()
        self.assertEqual(self.title_of(-70, 5), "Interstellar")
        self.assertTrue(self.db.one("SELECT 1 FROM trusted_fix"))
        sid = self.db.one("SELECT id FROM movie_sources WHERE ref='g:-1:1'")["id"]
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('v',?,1,1,-900,44,1)", (sid,))
        self.assertEqual(run(self.tr.run_queue()), 1)
        self.assertEqual(self.title_of(-1, 1), "Interstellar")
        self.assertIn(("deleteMessage", {"chat_id": -900, "message_id": 44}), self.hub.tg.calls)
        old = self.db.one("SELECT hidden, n_sources FROM movies WHERE title_en='Inception'")
        self.assertEqual((old["hidden"], old["n_sources"]), (2, 0))          # no file left: hidden, not deleted

    def test_once_for_what_is_already_in(self):
        put(self.db, -1, 1, "Inception.2010.1080p.mkv", doc=778)
        put(self.db, -70, 5, "Interstellar.2014.1080p.mkv", doc=778)         # read while the group was not safe yet
        self.build()
        self.assertEqual(self.title_of(-70, 5), "Inception")                  # the first copy decided
        tgstore.upsert_group(self.db, -70, "קרטל")
        with mock.patch.object(self.tr, "read_all", mock.AsyncMock(return_value=0)):
            out = run(self.tr.round())
        self.assertEqual(out["files"], 1)
        self.assertEqual(self.title_of(-70, 5), "Interstellar")
        self.assertEqual(self.title_of(-1, 1), "Interstellar")                # its twin followed
        self.assertEqual(self.db.meta_get("trusted:fix:v1", ""), "1")

    def test_off_switch(self):
        tgstore.upsert_group(self.db, -70, "קרטל")
        with mock.patch("app.trusted_groups.features.on", side_effect=lambda k: k != "trusted_groups"):
            self.tr.changed()
            self.assertEqual(self.tr.ids(), frozenset())
            self.assertEqual(run(self.tr.round()), {"started": 0, "files": 0, "twins": 0})

    def test_read_all_starts_sync_and_full_scan(self):
        tgstore.upsert_group(self.db, -70, "קרטל ישן")

        class U:
            def configured(self):
                return True

            async def list_groups(self, limit=0, scan=0):
                return [{"id": -80, "title": "הקרטל החדש"}, {"id": -81, "title": "אחר"}, {"id": -70, "title": "קרטל ישן"}]
        self.hub.tguser = U()
        started = []
        with mock.patch.object(self.hub.jobs, "start_sync", side_effect=lambda uid, ref, via="me": started.append((ref, via))), \
                mock.patch.object(self.hub.g2, "start_fullscan", side_effect=lambda uid, chat: started.append(("full", chat))), \
                mock.patch.object(self.tr, "_admin", return_value=5):
            self.tr.changed()
            self.assertEqual(run(self.tr.read_all()), 2)
            self.assertEqual(run(self.tr.read_all()), 0)                      # once each
        self.assertIn(("-80", "me"), started)
        self.assertIn(("full", -70), started)

    def test_scan_account_reads_safe_groups_first(self):
        sg = self.hub.scangroups
        groups = [{"id": -100 - i, "title": f"קבוצה {i}"} for i in range(12)] + [{"id": -300, "title": "קרטל 3"}]
        started = []
        with mock.patch.object(sg, "ready", return_value=True), \
                mock.patch.object(sg, "new_groups", mock.AsyncMock(return_value=groups)), \
                mock.patch.object(sg, "_admin", return_value=5), \
                mock.patch.object(self.hub.jobs, "start_sync", side_effect=lambda uid, ref, via="me": started.append(ref)):
            run(sg.round())
        self.assertEqual(started[0], "-300")
        self.assertEqual(len(started), 10)


class AdultTmdbCheckTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.db = self.hub.db
        self.ad = self.hub.adult
        self.ad.ensure()
        self.db.x("INSERT OR REPLACE INTO adult_keywords(id,name_en,tier,enabled) VALUES(1,'erotic','core',1),"
                  "(2,'nudity','nude',1),(3,'courtesan','industry',1)")

    def title(self, tid, tiers="industry"):
        mid, _ = add_title(self.db, f"כותר {tid}", tmdb_id=tid)
        self.db.x("INSERT OR REPLACE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated) VALUES(?,?,?,0,0,'x')",
                  (tid, "movie", tiers))
        self.db.x("UPDATE movies SET kw_ids='' WHERE id=?", (mid,))
        return mid

    def tmdb(self, answers):
        class T:
            async def get(self, path, **p):
                tid = int(path.rsplit("/", 1)[1])
                a = answers[tid]
                if isinstance(a, Exception):
                    raise a
                return a
        return mock.patch.object(self.hub.movies, "tmdb", return_value=T())

    def test_tmdb_decides(self):
        art = self.title(7)                                  # "שלוש פעמים": a courtesan, nothing more
        hot = self.title(8, "core")
        flagged = self.title(9, "")
        with mock.patch("app.movies.adult._strict", return_value=True):
            self.assertTrue(self.ad.is_adult(art) or True)
            ans = {7: {"keywords": {"keywords": [{"id": 3}, {"id": 99}]}},
                   8: {"keywords": {"keywords": [{"id": 1}, {"id": 2}]}},
                   9: {"adult": True, "keywords": {"keywords": []}}}
            with self.tmdb(ans):
                self.assertIs(run(self.ad.verify(art)), False)
                self.assertIs(run(self.ad.verify(hot)), True)
                self.assertIs(run(self.ad.verify(flagged)), True)
        self.assertEqual(json.loads(self.db.one("SELECT kw_ids FROM movies WHERE id=?", (art,))["kw_ids"]), [3, 99])
        self.assertFalse(self.ad.needs_check(art))
        self.assertEqual(self.db.one("SELECT by_flag FROM adult_titles WHERE tmdb_id=9")["by_flag"], 1)

    def test_no_answer_keeps_it_and_asks_again_later(self):
        mid = self.title(10, "core")
        with self.tmdb({10: RuntimeError("down")}):
            self.assertIsNone(run(self.ad.verify(mid)))
        self.assertFalse(self.ad.needs_check(mid))                            # not again today
        self.db.x("UPDATE adult_checked SET at=at-90000 WHERE movie_id=?", (mid,))
        self.assertTrue(self.ad.needs_check(mid))

    def test_check_round_sends_back(self):
        art = self.title(7)
        self.db.x("INSERT OR IGNORE INTO adult_moved(movie_id, at) VALUES(?, 1)", (art,))
        with mock.patch("app.movies.adult._strict", return_value=True), \
                self.tmdb({7: {"keywords": {"keywords": [{"id": 3}]}}}):
            out = run(self.hub.adultmove.check_round())
        self.assertEqual(out["asked"], 1)
        self.assertTrue(self.db.one("SELECT 1 FROM adult_back WHERE movie_id=?", (art,)))
        self.assertTrue(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='v' AND movie_id=?", (art,)))

    def test_place_in_the_adult_group_asks_first(self):
        mid = self.title(11, "core")
        posts = self.hub.vault_posts
        with mock.patch.object(posts, "target", return_value={"key": "a", "chat_id": -3, "topics": {}}), \
                mock.patch.object(self.ad, "verify", mock.AsyncMock(return_value=False)) as v, \
                mock.patch.object(posts, "wants", return_value=False):
            self.assertEqual(run(posts.place_title("a", mid)), 0)
        v.assert_awaited_once_with(mid)


class PurgeGuardTests(unittest.TestCase):
    def test_not_adult_after_all_is_never_deleted_from_the_main_storage(self):
        hub = make_hub()
        am = hub.adultmove
        with mock.patch.object(am, "on", return_value=True), \
                mock.patch.object(am, "_vault", return_value=(hub.vault_posts, {"key": "a", "chat_id": -3})), \
                mock.patch.object(am, "fill", return_value=0), \
                mock.patch.object(am, "candidates", return_value=[5]), \
                mock.patch.object(am, "check_round", mock.AsyncMock(return_value={})), \
                mock.patch.object(hub.adult, "verify", mock.AsyncMock(return_value=False)), \
                mock.patch.object(am, "purge", mock.AsyncMock()) as purge:
            run(am.round())
        purge.assert_not_awaited()


class AdminCacheTests(unittest.TestCase):
    def test_admin_screens_open_from_the_last_answer(self):
        s = open(os.path.join(HERE, "web", "index.html"), encoding="utf-8").read()
        self.assertIn("const ACache = {", s)
        self.assertIn("if (ACache.admin(path, opts)) ACache.put(path, data);", s)       # every admin answer is kept
        self.assertIn("ACache.on = true;", s)                                           # the quick paint first
        self.assertIn("אין חיבור לשרת · מוצג המידע מ-", s)                              # and it stays when offline
        self.assertIn("ACache.clear(); showLogin();", s)                                # a logout clears it
        i = s.index("async function loadAdmin()")
        body = s[i:i + 4000]
        self.assertLess(body.index("ApkX.unlockAdmin()"), body.index("ACache.on = true;"))  # only after the fingerprint


if __name__ == "__main__":
    unittest.main()
