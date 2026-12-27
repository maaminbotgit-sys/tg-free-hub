"""2.51.3: adult means adult content (not an age rating alone) and what was moved for a rating comes back; a full scan
is shared by both accounts; several tasks at once (a queue per account); the load in /crew; only groups the personal
account is not in."""
import asyncio
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from tests.test_v234 import Fast, add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class Base(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db = self.hub.db
        self.hub.adult.ensure()


class StrictTests(Base):
    def title(self, name, tid, tiers="", by_flag=0, by_cert=1):
        mid, sids = add_title(self.db, name, tmdb_id=tid)
        self.db.x("INSERT OR REPLACE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated) VALUES(?,?,?,?,?,?)",
                  (tid, "movie", tiers, by_flag, by_cert, "x"))
        return mid, sids

    def test_an_age_rating_alone_is_not_adult(self):
        ad = self.hub.adult
        horror, _ = self.title("רוצח פסיכי", 1)                           # R / 18 only
        erotic, _ = self.title("ארוטי", 2, tiers="core")
        flagged, _ = self.title("מסומן", 3, by_flag=1, by_cert=0)
        self.assertIsNone(ad.tiers_of(horror))
        self.assertEqual(ad.tiers_of(erotic), ["core"])
        self.assertEqual(ad.tiers_of(flagged), [])
        with mock.patch("app.features.on", side_effect=lambda k: k != "adult_strict"):
            self.assertEqual(ad.tiers_of(horror), [])                         # off: as before

    def test_sent_back_and_cleaned_from_the_adult_group(self):
        am, ad = self.hub.adultmove, self.hub.adult
        mid, sids = self.title("רוצח פסיכי", 1)
        self.db.x("INSERT INTO movie_genres(movie_id, genre) VALUES(?, ?)", (mid, ad.PARENT if hasattr(ad, "PARENT") else 91001))
        self.db.x("INSERT INTO adult_moved(movie_id, at) VALUES(?, 1)", (mid,))
        self.assertEqual(am.wrongly_moved(), [mid])
        self.assertEqual(am.send_back(), 1)
        self.assertFalse(ad.is_adult(mid))
        self.assertTrue(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='v' AND movie_id=? AND prio=1", (mid,)))
        t = {"key": "a", "chat_id": -300, "topics": {}}
        with mock.patch.object(am, "_vault", return_value=(self.hub.vault_posts, t)), \
                mock.patch.object(am, "_clear_target", mock.AsyncMock(return_value=(3, True))) as clear:
            self.assertEqual(run(am.back_round()), 0)                          # not whole in the main storage yet
            clear.assert_not_called()
            self.db.x("DELETE FROM vp_queue WHERE tkey='v'")
            for sid in sids:
                self.db.x("INSERT INTO vp_files(tkey, source_id, movie_id, post, msg_id, chat_id, added) VALUES('v',?,?,?,5,-1009,1)",
                          (sid, mid, mid))
            self.assertEqual(run(am.back_round()), 1)
            clear.assert_awaited()
        self.assertIsNone(self.db.one("SELECT 1 FROM adult_back WHERE movie_id=?", (mid,)))

    def test_the_hunt_and_tmdb_skip_rating_only(self):
        self.title("רוצח פסיכי", 1)
        self.db.x("DELETE FROM movie_sources")
        self.db.x("INSERT OR REPLACE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated) VALUES(2,'movie','core',0,1,'x')")
        with mock.patch("app.features.on", side_effect=lambda k: True):
            self.assertEqual([r["tmdb_id"] for r in self.hub.adulthunt.missing()], [2])
        seen = []

        async def page(tmdb, s, kw, cert, p, votes=None):
            seen.append(s)
            return []
        with mock.patch.object(self.hub.adult, "discover_page", side_effect=page), \
                mock.patch.object(self.hub.movies, "tmdb", return_value=object()), \
                mock.patch.object(self.hub.adult, "keyword_ids", return_value=[5]):
            run(self.hub.adulthunt.deep_round(1))
        self.assertNotIn(3, seen)


class FullScanTests(Base):
    def test_both_accounts_share_one_full_scan(self):
        g2 = self.hub.g2
        ids = list(range(1, 241))

        class C:
            def __init__(self, name):
                self.name, self.got = name, []

            async def get_messages(self, ent, limit=1):
                return [SimpleNamespace(id=ids[-1])]

            def iter_messages(self, ent, reverse=True, offset_id=0, max_id=0, wait_time=0, **kw):
                me = self

                async def gen():
                    for i in ids:
                        if offset_id < i < max_id:
                            me.got.append(i)
                            await asyncio.sleep(0)
                            yield SimpleNamespace(id=i)
                return gen()
        a, b = C("scan"), C("me")
        readers = [("scan", None, a, "E"), ("me", None, b, "E")]
        stored = []
        job = SimpleNamespace(detail="", result="", title="קבוצה · סריקה מלאה")
        with mock.patch("app.tguser.history.normalize_message", side_effect=lambda m, chat: m), \
                mock.patch("app.groups_v232.tgstore.upsert_media", side_effect=lambda db, chat, batch: stored.extend(x.id for x in batch)
                           or len(batch)), \
                mock.patch.object(g2, "refresh_counts", mock.AsyncMock(return_value={"video": 240})), \
                mock.patch.object(self.hub.movies, "build_async", mock.AsyncMock(return_value={"new_titles": 2})), \
                mock.patch.dict("sys.modules", {"telethon.tl.types": None}):
            run(g2._do_fullscan_split(job, -1005, readers))
        self.assertEqual(sorted(stored), ids)                                  # every message once
        self.assertTrue(a.got and b.got)                                       # both worked
        self.assertFalse(set(a.got) & set(b.got))                              # never the same part twice
        self.assertEqual(self.db.meta_get("fullscan:-1005:complete"), "1")
        self.assertIn("חשבון הסריקה סרק", job.result)
        plan = json.loads(self.db.meta_get("fullscan:-1005:split"))
        self.assertGreater(len(plan["cuts"]), 10)

    def test_one_account_the_old_way(self):
        g2 = self.hub.g2
        with mock.patch.object(g2, "_readers", mock.AsyncMock(return_value=[("me", None, None, None)])), \
                mock.patch.object(g2, "_do_fullscan_split", mock.AsyncMock()) as split, \
                mock.patch.object(g2, "scanner", side_effect=RuntimeError("old way")):
            with self.assertRaises(RuntimeError):
                run(g2._do_fullscan(SimpleNamespace(detail=""), -1005))
        split.assert_not_awaited()


class ParallelTests(Base):
    def test_a_queue_per_account(self):
        from app.jobs import Jobs
        jobs = Jobs(self.hub)
        su = SimpleNamespace(configured=lambda: True)
        with mock.patch.object(self.hub.g2, "scan_user", su, create=True), \
                mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(jobs, "_start", return_value="job") as st:
            admin = sorted(self.hub.s.admin_ids)[0]
            jobs.start_sync(admin, "-1001")
            jobs.start_sync(admin, "-1002", via="scan")
        self.assertEqual([c.kwargs["lane"] for c in st.call_args_list], ["sync", "sync:scan"])
        self.assertGreaterEqual(jobs.sem._value, 3)                             # heavy jobs side by side

    def test_load_line(self):
        line = self.hub.crew.load_line()
        self.assertIn("🖥 עומס עכשיו", line)
        self.assertIn("זיכרון הבוט", line)
        self.assertIn("🖥", self.hub.crew.screen()[0])


if __name__ == "__main__":
    unittest.main()
