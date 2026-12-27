"""2.51.4: nothing goes to a forum's General (what is there comes out and back to its topic), and the adult group is
not also a group of genres (a children's film was sent into it by genre); the admin tab shows at once."""
import asyncio
import os
import sys
import unittest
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
        self.db, self.posts = self.hub.db, self.hub.vault_posts


class NoGeneralTests(Base):
    def test_no_topic_no_send(self):
        mid, _ = add_title(self.db, "סוכנות בילוש לחיות מחמד")
        t = {"key": "m-500", "chat_id": -500, "topics": {"by": "genre"}, "layout": "group"}
        with mock.patch.object(self.posts, "members", return_value=[{"id": mid, "type": "movie"}]), \
                mock.patch.object(self.posts, "main_genre", return_value=0):
            self.assertTrue(self.posts.no_topic(t, 0, mid))
            self.assertEqual(run(self.posts._place(t, mid, None, False)), 0)
        self.assertFalse([c for c in self.hub.tg.calls if c[0].startswith(("send", "copy"))])
        self.assertFalse(self.posts.no_topic({"key": "o", "chat_id": -7, "topics": {}}, 0, mid))      # not a forum: as before
        self.assertFalse(self.posts.no_topic(t, 55, mid))

    def test_the_adult_group_is_not_a_genre_group(self):
        g = '{"by": "genre"}'
        self.db.x("INSERT INTO genre_mirrors(chat_id, title, genres, forum, topics, added) VALUES(-500, 'ממם', '[10751]', 1, ?, 1), "
                  "(-600, 'ז׳אנרים', '[10751]', 1, ?, 1)", (g, g))
        with mock.patch("app.features.on", side_effect=lambda k: True), \
                mock.patch.object(self.hub.adult, "vault", return_value={"chat_id": -500, "chat_type": "supergroup", "topics": {}}):
            keys = [t["key"] for t in self.posts.targets()]
        self.assertNotIn("m-500", keys)
        self.assertIn("m-600", keys)

    def test_general_posts_come_out_and_are_queued_again(self):
        pf = self.hub.placefix
        self.db.x("INSERT INTO vp_posts(tkey, movie_id, chat_id, thread, post_id, layout) VALUES('v', 7, -1009, 0, 70, 2), "
                  "('v', 8, -1009, 11, 80, 2)")
        with mock.patch.object(self.hub.adultmove, "_clear_target", mock.AsyncMock(return_value=(2, True))) as clear:
            n = run(pf.general_round())
        self.assertEqual(n, 1)
        self.assertEqual(clear.await_args[0][1], 7)
        self.assertTrue(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='v' AND movie_id=7"))

    def test_genre_posts_leave_the_adult_group(self):
        pf = self.hub.placefix
        self.db.x("INSERT INTO vp_posts(tkey, movie_id, chat_id, thread, post_id, layout) VALUES('m-500', 3, -500, 0, 30, 2), "
                  "('m-500', 4, -500, 9, 40, 2)")
        with mock.patch.object(pf, "adult_chat", return_value=-500), \
                mock.patch.object(self.hub.adultmove, "_clear_target", mock.AsyncMock(return_value=(2, True))) as clear:
            self.assertEqual(run(pf.mixed_round()), 2)
        self.assertEqual({c.args[1] for c in clear.await_args_list}, {3, 4})


class HuntListTests(Base):
    def test_the_list_of_names(self):
        import json
        self.hub.adult.ensure()
        db = self.db
        for tid, title, orig in ((1, "תשוקה אסורה", "Forbidden Lust"), (2, "לילה", "Night Desire")):
            db.x("INSERT OR REPLACE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated,title,orig_title,year,popularity) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?)", (tid, "movie", "core", 1, 0, "x", title, orig, 2001, 1.0))
        db.x("INSERT OR REPLACE INTO adult_hunt(tmdb_id, names, year, searched) VALUES(1, ?, 2001, 5)",
             (json.dumps(["תשוקה אסורה", "Forbidden Lust", "תשוקה בלילה"]),))
        with mock.patch("app.features.on", side_effect=lambda k: True):
            head, body = self.hub.adulthunt.report()
        self.assertIn("ל-2 אין עדיין קובץ", head)
        self.assertIn("✅ תשוקה אסורה / Forbidden Lust / תשוקה בלילה (2001) · TMDB 1", body)
        self.assertIn("❔ לילה / Night Desire (2001) · TMDB 2", body)

    def test_the_button_sends_the_file(self):
        with mock.patch.object(self.hub.crew, "adult_ok", return_value=True), \
                mock.patch.object(self.hub.adulthunt, "report", return_value=("ראש", "רשימה")), \
                mock.patch.object(self.hub.tg, "send_document_bytes", mock.AsyncMock(), create=True) as doc:
            run(self.hub.crew.callback(777, 7, "crew:huntlist", "cb", None))
        doc.assert_awaited()
        self.assertEqual(doc.await_args[0][1], "adult-hunt.txt")


class PickerTests(Base):
    """"❓ איזה סרט זה?": ▶️ watch the file, ✍️ type its name -> TMDB with posters, and whether it is in the catalog."""

    def setup_ask(self):
        import json
        mid, sids = add_title(self.db, "ענק", file_row=False)
        self.db.x("INSERT INTO hs_files(source_id, huge_id, state, cands, at) VALUES(?,?,?,?,1)",
                  (sids[0], mid, "ask", json.dumps([{"tmdb_id": 1, "title": "אל תביט לאחור", "year": 2020, "runtime": 85},
                                                    {"tmdb_id": 2, "title": "Lethal Seduction", "year": 2015, "runtime": 80}])))
        return mid, sids[0]

    def test_the_new_buttons(self):
        self.setup_ask()
        _text, kb = self.hub.split.render()
        data = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        self.assertTrue(any(d.startswith("hs:w:") for d in data))
        self.assertTrue(any(d.startswith("hs:t:") for d in data))

    def test_watch_sends_the_file(self):
        _mid, sid = self.setup_ask()
        with mock.patch.object(self.hub, "is_admin", return_value=True), \
                mock.patch.object(self.hub.movies, "send", mock.AsyncMock(return_value="ok")) as send:
            run(self.hub.split.callback(777, 7, f"hs:w:{sid}", "cb"))
        self.assertEqual(send.await_args[0], (sid, 777))

    def test_type_a_name_and_pick(self):
        from types import SimpleNamespace
        _mid, sid = self.setup_ask()
        known, _ = add_title(self.db, "Lethal Seduction", tmdb_id=2)
        self.hub.bot_ref = SimpleNamespace(pending={})
        with mock.patch.object(self.hub, "is_admin", return_value=True):
            run(self.hub.split.callback(777, 7, f"hs:t:{sid}", "cb"))
        self.assertEqual(self.hub.bot_ref.pending[777], f"hs_name:{sid}")

        class T:
            async def get(self, path, **kw):
                if path.startswith("/search"):
                    return {"results": [{"id": 2, "title": "Lethal Seduction", "release_date": "2015-01-01", "poster_path": "/p.jpg"},
                                        {"id": 3, "title": "Lethal Love", "release_date": "2016-01-01", "poster_path": ""}]}
                return {"runtime": 80}
        with mock.patch.object(self.hub.movies, "tmdb", return_value=T()):
            run(self.hub.split.on_name(777, 7, sid, "Lethal Seduction 2015"))
        photos = [c for c in self.hub.tg.calls if c[0] == "sendPhoto"]
        self.assertEqual(len(photos), 1)
        self.assertIn("✅ כבר בקטלוג", photos[0][1]["caption"])
        self.assertTrue(any("🆕 עוד לא בקטלוג" in m[1] for m in self.hub.tg.sent))
        with mock.patch.object(self.hub, "is_admin", return_value=True), \
                mock.patch.object(self.hub.split, "move", mock.AsyncMock(return_value="done")) as mv:
            run(self.hub.split.callback(777, 7, f"hs:c:{sid}:2", "cb"))
        self.assertEqual(mv.await_args[0][1], 2)

    def test_the_bot_routes_the_typed_name(self):
        import inspect
        from app import bot
        self.assertIn('startswith("hs_name:")', inspect.getsource(bot))


class StrongAdultTests(Base):
    """"Big George Foreman" in 🔞 יחסים: an affair / a love triangle alone is not adult content."""

    def title(self, name, tid, tiers, kws, by_flag=0, by_cert=0):
        import json
        mid, _ = add_title(self.db, name, tmdb_id=tid)
        self.db.x("UPDATE movies SET kw_ids=? WHERE id=?", (json.dumps(kws), mid))
        self.db.x("INSERT OR REPLACE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated) VALUES(?,?,?,?,?,?)",
                  (tid, "movie", tiers, by_flag, by_cert, "x"))
        return mid

    def test_weak_and_strong(self):
        ad = self.hub.adult
        ad.ensure()
        self.db.x("INSERT OR REPLACE INTO adult_keywords(id,name_en,tier,enabled) VALUES(1,'affair','relations',1),"
                  "(2,'erotic','core',1),(3,'nudity','nude',1),(4,'stripper','industry',1)")
        boxer = self.title("Big George Foreman", 10, "relations", [1], by_cert=1)
        drama = self.title("דרמה עם חשפנית", 11, "industry", [4], by_cert=1)
        erotic = self.title("ארוטי", 12, "core", [2], by_cert=1)
        two = self.title("שתיים", 13, "core,nude", [2, 3])
        one_unrated = self.title("אחד", 14, "core", [2])
        flagged = self.title("מסומן", 15, "", [], by_flag=1)
        with mock.patch("app.features.on", side_effect=lambda k: True):
            self.assertIsNone(ad.tiers_of(boxer))
            self.assertIsNone(ad.tiers_of(drama))
            self.assertEqual(ad.tiers_of(erotic), ["core"])
            self.assertEqual(ad.tiers_of(two), ["core", "nude"])
            self.assertIsNone(ad.tiers_of(one_unrated))
            self.assertEqual(ad.tiers_of(flagged), [])


class SplitByNameTests(Base):
    def test_the_files_own_name_decides(self):
        from app.huge_split import HugeSplit
        o = [{"tmdb_id": 1, "title": "אל תביט לאחור", "orig": "Don't Look Back", "year": 2020},
             {"tmdb_id": 2, "title": "Lethal Seduction", "orig": "Lethal Seduction", "year": 2015}]
        self.assertEqual(HugeSplit.by_name("@Kande76_Lethal.Seduction.2015.720p.BRRip.mp4", o)["tmdb_id"], 2)
        self.assertIsNone(HugeSplit.by_name("video.mp4", o))
        self.assertIsNone(HugeSplit.by_name("Lethal.Seduction.1990.mp4", o))       # another year

    def test_waiting_ones_are_resolved(self):
        import json
        mid, sids = add_title(self.db, "ענק", file_row=False)
        self.db.x("UPDATE movie_sources SET name='@Kande76_Lethal.Seduction.2015.720p.BRRip.mp4' WHERE id=?", (sids[0],))
        self.db.x("INSERT INTO hs_files(source_id, huge_id, state, cands, at) VALUES(?,?,?,?,1)",
                  (sids[0], mid, "ask", json.dumps([{"tmdb_id": 1, "title": "אל תביט לאחור", "year": 2020},
                                                    {"tmdb_id": 2, "title": "Lethal Seduction", "year": 2015}])))
        self.assertEqual(self.hub.split.resolve_asked(), 1)


class ReviewRouteTests(unittest.TestCase):
    def test_the_queue_reaches_its_route(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        s = open(os.path.join(here, "app", "admin_web.py"), encoding="utf-8").read()
        i = s.index('@app.get("/api/admin/review")')
        block = s[i:i + 900]
        self.assertIn("if kind:", block)
        self.assertLess(block.index("movie_accuracy"), block.index('need("review_lists")'))


class RolesTests(Base):
    def test_roles_screen_and_changes(self):
        posts = self.hub.vault_posts
        g = '{"by": "genre"}'
        self.db.x("INSERT INTO genre_mirrors(chat_id, title, genres, forum, topics, added) VALUES(-500, 'ממם', '[]', 1, ?, 1)", (g,))
        with mock.patch.object(self.hub.adult, "vault", return_value={"chat_id": -500, "chat_type": "supergroup", "title": "ממם",
                                                                      "topics": {}}), \
                mock.patch.object(self.hub.roles, "adult_ok", return_value=True):
            text, kb = self.hub.roles.screen(777)
            self.assertIn("📦 המחסן הראשי", text)
            self.assertIn("גם כקבוצת המבוגרים וגם כקבוצת ז'אנרים", text)
            gtext, gkb = self.hub.roles.group_screen(777, -500)
            data = [b["callback_data"] for row in gkb["inline_keyboard"] for b in row]
            self.assertIn("gr:un:m:-500", data)
            self.assertIn("gr:un:a:-500", data)
            with mock.patch.object(self.hub, "is_admin", return_value=True):
                run(self.hub.roles.callback(777, 7, "gr:un:m:-500", "cb", None))
        self.assertFalse(posts.mirrors())

    def test_command_and_button(self):
        import inspect
        from app import bot
        from app.polling import ADMIN_COMMANDS
        self.assertIn('data.startswith("gr:")', inspect.getsource(bot))
        self.assertIn("roles", [c for c, _ in ADMIN_COMMANDS])
        _t, kb = self.hub.crew.screen()
        self.assertIn("gr:all", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])


class AdminTabTests(unittest.TestCase):
    def test_the_tab_shows_at_once_and_late_answers_stay_out(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        s = open(os.path.join(here, "web", "index.html"), encoding="utf-8").read()
        self.assertIn("טוען את הניהול…", s)
        self.assertIn("state.adminSeq", s)
        self.assertIn('if (state.tab !== "admin") return;', s)
        main = open(os.path.join(here, "app", "main.py"), encoding="utf-8").read()
        self.assertIn("await asyncio.to_thread(insights.dashboard", main)


if __name__ == "__main__":
    unittest.main()


from tests.test_v2510 import Base as _Base10, HuntTests as _Hunt  # noqa: E402


class HuntIsTheFileTests(_Base10):
    """2.51.5: "שלוש פעמים" inside a promo's caption made a 74-second episode of another show the film."""
    tmdb_title, names = _Hunt.tmdb_title, _Hunt.names

    def setUp(self):
        super().setUp()
        self.h = self.hub.adulthunt
        self.h.sleep = mock.AsyncMock()
        self.hub.adult.ensure() if hasattr(self.hub.adult, "ensure") else None
    CAP = "🎬 הסוד של אבימור – פרק 4: חדר האוכל\n\nאיך מאכילים מאות אורחים, שלוש פעמים ביום, כל ימי החג – ושכל אחד ירגיש כמו בבית?"

    def idx(self):
        self.tmdb_title(7, "שלוש פעמים", "Three Times", 2005)
        self.names(7, ["שלוש פעמים", "Three Times", "最好的時光"], 2005)
        return self.h.index()

    def test_a_phrase_in_a_caption_is_not_the_film(self):
        idx = self.idx()
        promo = {"file_name": "", "text": self.CAP, "duration": 74, "size": 24 * 2**20}
        self.assertEqual(self.h.match(idx, f"\n{self.CAP}"), 7)                    # the words are there...
        self.assertEqual(self.h.hit(idx, promo), 0)                                # ...but it is not the film
        self.assertEqual(self.h.hit(idx, dict(promo, duration=0, size=0)), 0)      # an episode of another show, by itself
        film = {"file_name": "Three.Times.2005.720p.mkv", "text": "", "duration": 7800, "size": 1500 * 2**20}
        self.assertEqual(self.h.hit(idx, film), 7)
        self.assertEqual(self.h.hit(idx, {"file_name": "video.mp4", "text": "שלוש פעמים (2005)\nדרמה", "duration": 7800}), 7)
        self.assertEqual(self.h.hit(idx, dict(film, duration=600)), 0)              # ten minutes: not the film
        self.assertEqual(self.h.hit(idx, dict(film, size=20 * 2**20)), 0)           # 20MB: not the film
        self.assertEqual(self.h.hit(idx, dict(film, file_name="Three.Times.2005.trailer.mkv")), 0)

    def test_the_wrong_ones_come_off_once(self):
        self.idx()
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text,kind,file_name,size,duration) VALUES(-1009,8,1,'d',?,?,?,?,?)",
                  (self.CAP, "video", "", 24 * 2**20, 74))
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text,kind,file_name,size,duration) VALUES(-1009,9,1,'d','',?,?,?,?)",
                  ("video", "Three.Times.2005.720p.mkv", 1500 * 2**20, 7800))
        rows = [dict(r) for r in self.db.q("SELECT chat_id, msg_id, text, kind, file_name, size, duration, ts FROM tg_messages "
                                           "WHERE chat_id=-1009 ORDER BY msg_id")]
        with mock.patch.object(self.hub.adult, "classify", return_value=True):
            self.assertEqual(self.h.attach(7, rows[:1], "tg:scan"), 1)            # as the old check let it in
        mid = int(self.db.one("SELECT id FROM movies WHERE tmdb_id=7")["id"])
        sid = int(self.db.one("SELECT id FROM movie_sources WHERE ref='g:-1009:8'")["id"])
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('a',?,?,?,-3003,77,1)", (sid, mid, mid))
        self.assertEqual(len(self.h.wrong_hits()), 1)
        self.assertEqual(run(self.h.unhunt()), 1)
        self.assertFalse(self.db.one("SELECT 1 FROM movie_sources WHERE id=?", (sid,)))
        self.assertFalse(self.db.one("SELECT 1 FROM adult_hits WHERE msg_id=8"))
        self.assertEqual(self.db.one("SELECT hidden FROM movies WHERE id=?", (mid,))["hidden"], 2)
        self.assertIn(("deleteMessage", {"chat_id": -3003, "message_id": 77}), self.hub.tg.calls)
        self.assertEqual(self.db.meta_get("ahuntfix:v1", ""), "1")
        with mock.patch.object(self.hub.adult, "classify", return_value=True):     # the right file still comes in
            self.assertEqual(self.h.attach(7, rows[1:], "local"), 1)
        self.assertEqual(self.h.wrong_hits(), [])


class WatchBigTests(unittest.TestCase):
    def test_a_big_watch_button_under_send(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        s = open(os.path.join(here, "web", "movies.html"), encoding="utf-8").read()
        self.assertIn('h("div", { class: "d-cta" }, cta, best ? watchBig(best) : null)', s)
        i = s.index("function watchBig(s)")
        self.assertIn("watchRoute(s)", s[i:i + 300])                              # the same rules as the small ▶️


del _Hunt, _Base10


class RequestSameTitleTests(unittest.TestCase):
    def test_only_that_title_fulfils_it(self):
        from app.movies.personal import Personal
        ok = Personal.is_request
        self.assertTrue(ok("מטריקס", {"title": "מטריקס", "year": 1999}))
        self.assertTrue(ok("the matrix 1999", {"title": "מטריקס", "title_en": "The Matrix", "year": 1999}))
        self.assertTrue(ok("Matrix (2000)", {"title": "מטריקס", "title_en": "The Matrix", "year": 1999}))
        self.assertFalse(ok("מטריקס", {"title": "מטריקס 2: רילודד", "year": 2003}))
        self.assertFalse(ok("שלוש", {"title": "שלוש פעמים", "year": 2005}))
        self.assertFalse(ok("the matrix 2021", {"title": "מטריקס", "title_en": "The Matrix", "year": 1999}))


class HuntSameNameTests(unittest.TestCase):
    def test_another_year_is_another_film(self):
        from tests.test_v2510 import HuntTests

        class T(HuntTests):
            def runTest(self):
                self.tmdb_title(70, "תשוקה", "Desire", 2000)
                other, _ = add_title(self.db, "Desire", year=2017)
                self.db.x("INSERT OR IGNORE INTO movie_keys(key, movie_id) VALUES('movie:desire', ?)", (other,))
                mid = self.h._movie_for(70)
                self.assertNotEqual(mid, other)
                self.assertEqual(self.db.one("SELECT tmdb_id FROM movies WHERE id=?", (mid,))["tmdb_id"], 70)
                self.assertFalse(self.db.one("SELECT tmdb_id FROM movies WHERE id=?", (other,))["tmdb_id"] == 70)
        r = unittest.TestResult()
        T().run(r)
        self.assertEqual((r.errors, r.failures), ([], []))


class HideEmptyTests(Base):
    def test_a_title_with_no_file_is_hidden_and_comes_back(self):
        from app.title_fix import hide_empty
        full, _ = add_title(self.db, "יש קובץ")
        empty, sids = add_title(self.db, "אין קובץ")
        self.db.x("DELETE FROM movie_sources WHERE movie_id=?", (empty,))
        self.assertEqual(hide_empty(self.db), 1)
        self.assertEqual(self.db.one("SELECT hidden FROM movies WHERE id=?", (empty,))["hidden"], 2)
        self.assertEqual(self.db.one("SELECT hidden FROM movies WHERE id=?", (full,))["hidden"], 0)
        self.assertEqual(hide_empty(self.db), 0)
        self.assertEqual(hide_empty(self.db, [full]), 0)
