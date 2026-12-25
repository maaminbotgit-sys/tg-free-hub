"""2.42.0: a huge "title" (thousands of different files with an unclear name) is split into the real movies: the name
comes from the messages around each file, TMDB says which movie it is by the length closest to the file's, two close
ones are asked in a live banner in 📣, a twin of a file the title already has leaves the catalog, what is in a storage is
rebuilt under the right title, and the huge title stays huge."""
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
from app import huge_split as HS  # noqa: E402
from app import vault as V  # noqa: E402
from app import vault_posts as VP  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402

OLD = time.time() - 30 * 86400
MOVIES = {
    "inception": [{"id": 27205, "title": "התחלה", "original_title": "Inception", "release_date": "2010-07-15", "popularity": 80, "vote_count": 30000}],
    "dune": [{"id": 438631, "title": "חולית", "original_title": "Dune", "release_date": "2021-09-15", "popularity": 90, "vote_count": 12000},
             {"id": 841, "title": "חולית", "original_title": "Dune", "release_date": "1984-12-14", "popularity": 20, "vote_count": 2500}],
}
RUNTIME = {27205: 148, 438631: 155, 841: 137}


def run(c):
    return asyncio.run(c)


class FakeTM:
    def __init__(self):
        self.calls = []

    async def get(self, path, **p):
        self.calls.append((path, p))
        if path == "/search/movie":
            q = p["query"].lower()
            res = [r for k, v in MOVIES.items() if k in q for r in v]
            if p.get("year"):
                res = [r for r in res if r["release_date"].startswith(str(p["year"]))]
            return {"results": res}
        if path.startswith("/movie/"):
            return {"runtime": RUNTIME.get(int(path.rsplit("/", 1)[1]), 0)}
        return {}

    async def details(self, tmdb_id, kind="movie"):
        r = next(x for v in MOVIES.values() for x in v if x["id"] == tmdb_id)
        return {**r, "overview": "תקציר", "genres": [{"id": 18, "name": "דרמה"}], "runtime": RUNTIME.get(tmdb_id, 0)}


class Base(unittest.TestCase):
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()
        self.addCleanup(self._gap.stop)
        self._huge = mock.patch.dict(VP.HUGE, {"movie": 3, "series": 50})
        self._huge.start()
        self.addCleanup(self._huge.stop)
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})
        self.tm = FakeTM()
        self.hub.movies.tmdb = lambda: self.tm
        self.sp = self.hub.split

    def msg(self, chat, mid, text="", kind="text", size=0, duration=0):
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,reply_to,kind,size,duration) "
                  "VALUES(?,?,?,'',5,?,NULL,?,?,?)", (chat, mid, OLD, text, kind, size, duration))

    def huge(self, files):
        """files: [(minutes, size, text_before, text_after)] -> (huge id, source ids)."""
        mid, sids = add_title(self.db, "video", "movie", tuple((0, 0) for _ in files))
        for i, (sid, (mins, size, before, after)) in enumerate(zip(sids, files)):
            m_id = mid * 100 + i * 10                                   # room for the messages around each file
            self.db.x("UPDATE movie_sources SET duration=?, size=?, msg_id=?, ref=? WHERE id=?",
                      (int(mins * 60), size, m_id, f"g:-1001:{m_id}", sid))
            s = self.db.one("SELECT chat_id, msg_id FROM movie_sources WHERE id=?", (sid,))
            self.msg(s["chat_id"], s["msg_id"], "video", kind="video", size=size, duration=int(mins * 60))
            if before:
                self.msg(s["chat_id"], s["msg_id"] - 1, before)
            if after:
                self.msg(s["chat_id"], s["msg_id"] + 1, after)
        self.hub.movies._refresh({mid})
        return mid, sids

    def owner(self, sid):
        r = self.db.one("SELECT movie_id FROM movie_sources WHERE id=?", (sid,))
        return r["movie_id"] if r else None

    def tmdb_of(self, mid):
        return self.db.one("SELECT tmdb_id FROM movies WHERE id=?", (mid,))["tmdb_id"]


# ================================================================================================ deciding
class DecideTests(unittest.TestCase):
    def test_closest_length_wins(self):
        kind, pick = HS.HugeSplit.decide(150, [{"tmdb_id": 1, "runtime": 155}, {"tmdb_id": 2, "runtime": 137}])
        self.assertEqual((kind, pick[0]["tmdb_id"]), ("done", 1))

    def test_two_about_as_close_are_asked(self):
        kind, pick = HS.HugeSplit.decide(146, [{"tmdb_id": 1, "runtime": 155}, {"tmdb_id": 2, "runtime": 137}])
        self.assertEqual((kind, [p["tmdb_id"] for p in pick]), ("ask", [1, 2]))

    def test_far_from_everything_is_asked(self):
        self.assertEqual(HS.HugeSplit.decide(40, [{"tmdb_id": 1, "runtime": 155}])[0], "ask")

    def test_unknown_length(self):
        self.assertEqual(HS.HugeSplit.decide(0, [{"tmdb_id": 1, "runtime": 155}])[0], "done")
        self.assertEqual(HS.HugeSplit.decide(0, [{"tmdb_id": 1, "score": 1}, {"tmdb_id": 2, "score": 2}])[0], "ask")
        self.assertEqual(HS.HugeSplit.decide(100, [])[0], "none")


class NamesTests(Base):
    def test_names_from_the_texts(self):
        got = self.sp.names(["#סרטים", "https://t.me/x", "🎬 Inception (2010)\nמתורגם", "video"], "video")
        self.assertEqual(got, [("Inception", 2010)])


# ================================================================================================ a round
class SplitTests(Base):
    def test_name_before_or_after_and_length(self):
        hid, sids = self.huge([(148, 100, "", "🎬 Inception (2010)"), (151, 200, "Dune", ""), (90, 300, "", ""),
                               (95, 400, "", "")])
        r = run(self.sp.round())
        self.assertEqual(r["done"], 2)
        self.assertEqual(self.tmdb_of(self.owner(sids[0])), 27205)            # the name AFTER the file
        self.assertEqual(self.tmdb_of(self.owner(sids[1])), 438631)           # 151 minutes: the 2021 Dune (155), not 1984
        self.assertEqual(self.owner(sids[2]), hid)                            # no name: stays
        self.assertTrue(self.vp.huge(hid))                                    # and the huge title stays huge
        self.assertTrue(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='v' AND movie_id=?", (self.owner(sids[0]),)))

    def test_two_close_asked_in_the_storage_banner(self):
        hid, sids = self.huge([(146, 100, "Dune", ""), (90, 200, "", ""), (91, 300, "", ""), (92, 400, "", "")])
        self.hub.vault.news = mock.AsyncMock()
        r = run(self.sp.round())
        self.assertEqual(r["ask"], 1)
        text, kb = self.sp.render()
        self.assertIn("איזה סרט זה", text)
        self.assertIn("155 דק׳", text)
        self.assertIn("137 דק׳", text)
        self.assertEqual(kb["inline_keyboard"][0][0]["callback_data"], f"hs:p:{sids[0]}:0")
        self.assertTrue(self.hub.vault.news.await_count)
        run(self.sp.callback(5, -1009, f"hs:p:{sids[0]}:1", "cb"))             # not an admin: nothing
        self.assertEqual(self.owner(sids[0]), hid)
        run(self.sp.callback(1, -1009, f"hs:p:{sids[0]}:1", "cb"))
        self.assertEqual(self.tmdb_of(self.owner(sids[0])), 841)
        self.assertIn("אין קבצים שמחכים", self.sp.render()[0])

    def test_twin_of_a_file_the_title_has_is_removed(self):
        real, rs = add_title(self.db, "Inception", "movie", ((0, 0),), tmdb_id=27205)
        self.db.x("UPDATE movie_sources SET size=777 WHERE id=?", (rs[0],))
        hid, sids = self.huge([(148, 777, "Inception 2010", ""), (90, 1, "", ""), (91, 2, "", ""), (92, 3, "", "")])
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('v',?,?,?,-1009,500,?)",
                  (sids[0], hid, hid, OLD))
        r = run(self.sp.round())
        self.assertEqual(r["twins"], 1)
        self.assertIsNone(self.owner(sids[0]))
        self.assertTrue(self.db.one("SELECT 1 FROM dup_gone WHERE ref=?", (f"g:-1001:{hid * 100}",)))
        self.assertTrue(self.db.one("SELECT 1 FROM vp_trash WHERE chat_id=-1009 AND msg_id=500"))    # its storage copy goes
        self.assertFalse(self.db.one("SELECT 1 FROM vp_files WHERE source_id=?", (sids[0],)))

    def test_what_is_in_the_storage_is_rebuilt_under_the_right_title(self):
        hid, sids = self.huge([(148, 100, "Inception 2010", ""), (90, 1, "", ""), (91, 2, "", ""), (92, 3, "", "")])
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('v',?,?,?,-1009,500,?)",
                  (sids[0], hid, hid, OLD))
        run(self.sp.round())
        new = self.owner(sids[0])
        self.assertEqual(self.db.one("SELECT movie_id FROM vp_files WHERE source_id=?", (sids[0],))["movie_id"], new)
        run(self.vp.place_title("v", new))
        f = self.db.one("SELECT post, msg_id FROM vp_files WHERE tkey='v' AND source_id=?", (sids[0],))
        self.assertEqual(f["post"], new)                                     # now under its own post
        copies = [p for m, p in self.tg.calls if m in ("copyMessage", "copyMessages")]
        self.assertTrue(any(p.get("from_chat_id") == -1009 for p in copies))  # copied from the storage itself
        self.assertTrue(self.db.one("SELECT 1 FROM vp_trash WHERE chat_id=-1009 AND msg_id=500"))     # the old copy goes

    def test_texts_the_database_lost_are_read_by_the_account(self):
        hid, sids = self.huge([(148, 100, "", ""), (90, 1, "", ""), (91, 2, "", ""), (92, 3, "", "")])
        s = self.db.one("SELECT chat_id, msg_id FROM movie_sources WHERE id=?", (sids[0],))

        class M:
            def __init__(self, i, t):
                self.id, self.message = i, t

        class C:
            async def get_messages(self, ent, ids):
                return [M(s["msg_id"] + 1, "Inception (2010)")] if s["msg_id"] + 1 in ids else []
        tu = self.hub.tguser
        with mock.patch.object(tu, "configured", return_value=True), \
                mock.patch.object(tu, "client", mock.AsyncMock(return_value=C())), \
                mock.patch.object(tu, "peer", mock.AsyncMock(return_value="ent")):
            run(self.sp.round())
        self.assertEqual(self.tmdb_of(self.owner(sids[0])), 27205)

    def test_huge_titles_are_not_sent(self):
        hid, _ = self.huge([(90, 1, "", ""), (91, 2, "", ""), (92, 3, "", ""), (93, 4, "", "")])
        run(self.sp.round())
        self.assertEqual(run(self.vp.place_title("v", hid)), 0)


# ================================================================================================ the text after a file stays
class SlimTests(Base):
    def test_text_right_after_a_file_is_kept(self):
        from app import slim as S
        self.msg(-7, 10, "", kind="video")
        self.msg(-7, 11, "Inception (2010)")                                  # after the file
        self.msg(-7, 30, "שלום לכולם")                                         # nothing to do with a file
        self.msg(-7, 40, "the newest")
        self.db.meta_set("movies_rowid", str(self.db.one("SELECT MAX(rowid) m FROM tg_messages")["m"]))
        sl = self.hub.slim
        sl._backed_up = mock.AsyncMock(return_value=True)
        with mock.patch.object(S, "PAUSE", 0):
            run(sl.clean_chatter())
        left = {r["msg_id"] for r in self.db.q("SELECT msg_id FROM tg_messages WHERE chat_id=-7")}
        self.assertIn(11, left)
        self.assertNotIn(30, left)


class SwitchTests(unittest.TestCase):
    def test_switch(self):
        from app import features, newdefaults
        self.assertEqual(newdefaults.V2420_NEW, ["huge_split"])
        self.assertIn("huge_split", features.LIVE)
        self.assertIn("huge_split", features.CATALOG)


if __name__ == "__main__":
    unittest.main()
