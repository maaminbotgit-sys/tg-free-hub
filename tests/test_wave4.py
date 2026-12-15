"""Wave 4 (2.10.0): the personal side of the catalog, discovery, TMDB extras (digest), bot extras."""
import asyncio
import os
import sys
import time
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app.movies.personal import Personal  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = ["my_list", "watched_mark", "not_interested", "follow_series", "ratings_by_users", "comments_on_title",
        "report_broken_file", "auto_fix_broken", "missing_episodes", "real_seasons", "movie_requests", "new_episode_alert", "kids_mode", "kids_age_groups",
        "continue_watching", "send_history", "resend_last", "next_episode_btn", "send_whole_season", "most_sent_sort",
        "watch_time_stats", "year_in_review", "taste_clusters", "shared_watchlist", "tonight_picker", "mood_browse",
        "random_movie", "featured_row", "seasonal_rows", "year_filter", "rating_filter", "sort_options"]


def movie(db, title, kind="movie", year=2020, rating=7.0, genres=(28,), eps=0, season=1, age=-1):
    mid = db.x("INSERT INTO movies(key,type,title,year,rating,n_sources,added,age) VALUES(?,?,?,?,?,1,?,?)",
               (f"{kind}:{title}", kind, title, year, rating, time.time(), age))
    for g in genres:
        db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,?)", (mid, g))
    sids = []
    for e in range(1, eps + 1) if eps else [0]:
        sids.append(db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,season,episode,size,duration) VALUES(?,?,?,?,?,?,?,?,?)",
                         (mid, f"f:{mid}:{e}", "lib", 1, e, season if eps else 0, e, 10 ** 9, 2700)))
    return mid, sids


class PersonalTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.db = self.hub.db
        self.p: Personal = self.hub.movies.personal
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)

    def test_marks_and_rows(self):
        a, _ = movie(self.db, "אחד")
        self.p.mark(5, a, "list", True)
        self.assertTrue(self.p.marks_of(5, a)["list"])
        rows = self.p.home_rows(5)
        self.assertIn("mylist", [r["id"] for r in rows])
        self.hub.core.reg.set_state("my_list", "off", 1, force=True)
        with self.assertRaises(ValueError):
            self.p.mark(5, a, "list", False)

    def test_send_log_next_episode_season_continue(self):
        s, sids = movie(self.db, "סדרה", "series", eps=3)
        self.p.record_send(5, sids[0])
        self.assertEqual(self.p.next_episode(sids[0])["id"], sids[1])
        self.assertIsNone(self.p.next_episode(sids[2]))
        self.assertEqual(self.p.season_sources(s, 1), sids)
        self.assertEqual(self.p.continue_rows(5)[0]["id"], s)
        self.assertEqual(self.p.last_sent(5)["source_id"], sids[0])
        st = self.p.stats(5)
        self.assertEqual(st["week_files"], 1)
        self.assertEqual(self.p.year_review(5)["titles"], 1)
        self.assertEqual(self.db.one("SELECT send_count FROM movies WHERE id=?", (s,))["send_count"], 1)

    def test_votes_comments_moderation(self):
        a, _ = movie(self.db, "א")
        for u in (1, 2, 3):
            self.p.vote(u, a, 1)
        self.p.vote(4, a, -1)
        v = self.p.votes(a, 4)
        self.assertEqual((v["up"], v["down"], v["mine"], v["score"]), (3, 1, -1, 75))
        c = self.p.add_comment(5, a, "  סרט   מעולה ")
        self.assertEqual(self.p.comments(a)[0]["text"], "סרט מעולה")
        for _ in range(3):
            self.p.report_comment(c["id"])
        self.assertEqual(self.p.comments(a), [])                    # hidden after 3 reports
        self.assertEqual(len(self.p.reported_comments()), 1)

    def test_broken_report_offers_another_copy(self):
        a, (s1,) = movie(self.db, "א")
        s2 = self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,size) VALUES(?,?,?,?,?,?)", (a, "f:x", "lib", 1, 9, 5))
        r = self.p.report_broken(5, s1)
        self.assertEqual(r["alternative"]["id"], s2)
        self.assertEqual(len(self.p.broken()), 1)

    def test_requests_and_new_episodes_after_build(self):
        r = self.p.request(5, "מטריקס")
        self.assertFalse(r["exists"])
        s, sids = movie(self.db, "סדרה", "series", eps=2)
        self.p.mark(6, s, "follow", True)
        movie(self.db, "מטריקס")
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,season,episode) VALUES(?,?,?,?,?,1,3)", (s, "f:new", "lib", 1, 99))
        msgs = self.p.after_build()
        users = {u for u, _ in msgs}
        self.assertEqual(users, {5, 6})
        self.assertEqual(self.p.after_build(), [])                  # once

    def test_kids_filter(self):
        movie(self.db, "מבוגרים", age=17, genres=(53,))
        k, _ = movie(self.db, "לילדים", age=-1, genres=(16,))
        self.p.set_kids(5, "5-8")
        ids = [c["id"] for c in self.hub.movies.browse(extra=__import__("app.movies.personal", fromlist=["x"]).browse_where(5, self.p))["items"]]
        self.assertEqual(ids, [k])

    def test_discovery(self):
        for i in range(5):
            movie(self.db, f"קליל {i}", genres=(35,))
        self.assertTrue(self.p.random_pick(5, 35))
        self.assertTrue(self.p.mood(5, "light"))
        self.assertLessEqual(len(self.p.tonight(5, 120, "light", "movie")), 3)

    def test_taste(self):
        a, (sa,) = movie(self.db, "A")
        b, (sb,) = movie(self.db, "B")
        for u in (7, 8):
            self.p.record_send(u, sa)
        self.p.record_send(8, sb)
        self.assertEqual([r["id"] for r in self.p.taste(7)], [b])

    def test_shared_list(self):
        a, _ = movie(self.db, "א")
        lid = self.p.new_list(5, "בית")["id"]
        self.p.join_list(6, lid)
        self.p.list_toggle(6, lid, a, True)
        self.assertEqual([r["id"] for r in self.p.list_items(5, lid)], [a])
        with self.assertRaises(ValueError):
            self.p.list_items(9, lid)

    def test_tmdb_digest(self):
        res = {"runtime": 120, "credits": {"cast": [{"id": 1, "name": "שחקן", "character": "גיבור"}],
                                           "crew": [{"id": 2, "name": "במאית", "job": "Director"}]},
               "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "abc", "iso_639_1": "en"}]},
               "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "PG-13"}]}]},
               "watch/providers": {"results": {"IL": {"flatrate": [{"provider_name": "Netflix"}]}}},
               "similar": {"results": [{"id": 77}]}, "belongs_to_collection": {"id": 9, "name": "סדרת סרטים"}}
        d = Personal._digest(res, "movie")
        self.assertEqual((d["runtime"], d["age"], d["trailer"], d["providers"]), (120, 13, "abc", ["Netflix"]))
        self.assertEqual([p["role"] for p in d["people"]], ["cast", "director"])
        self.assertEqual(d["collection"]["id"], 9)

    def test_missing_episodes(self):
        s, _ = movie(self.db, "סדרה", "series", eps=2)
        out = self.p.missing(s, {"seasons": [{"n": 1, "episodes": 4}]})
        self.assertEqual(out, [{"season": 1, "episodes": 4, "have": 2, "missing": [3, 4]}])


class Wave4ApiTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()                  # (another test may have cleaned sys.modules)
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        self.hub = make_hub()
        self.app = create_app(self.hub.s)
        self.app.state.hub = self.hub
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)

    def req(self, m, u, body=None, user=None):
        return call(self.app, m, u, user=user or {"id": 5, "is_admin": False}, body=body)

    def test_browse_filters_and_marks(self):
        movie(self.hub.db, "ישן", year=1990, rating=5)
        new, _ = movie(self.hub.db, "חדש", year=2022, rating=8)
        st, r = self.req("GET", "/api/movies/browse?year_from=2000&min_rating=7")
        self.assertEqual([c["id"] for c in r["items"]], [new])
        self.req("POST", f"/api/movies/{new}/mark", {"kind": "nope", "on": True})
        st, r = self.req("GET", "/api/movies/browse")
        self.assertNotIn(new, [c["id"] for c in r["items"]])          # not interested: gone from the lists

    def test_me_and_more(self):
        a, _ = movie(self.hub.db, "א")
        st, r = self.req("GET", "/api/movies/me")
        self.assertIn("moods", r)
        st, r = self.req("GET", f"/api/movies/item/{a}/more")
        self.assertIn("list", r["marks"])
        self.assertIn("votes", r)

    def test_featured_admin_only_route(self):
        a, _ = movie(self.hub.db, "א")
        st, r = self.req("POST", f"/api/admin/movies/{a}/featured", {"on": True}, {"id": 1, "is_admin": True})
        self.assertTrue(r["featured"])
        self.assertIn("featured", [x["id"] for x in self.hub.movies.personal.global_rows()])


class Wave4BotTests(unittest.TestCase):
    def setUp(self):
        from app.bot import Bot
        self.hub = make_hub()
        self.bot = Bot(self.hub)
        self.hub.core.reg.set_many(KEYS + ["share_card_image", "inline_share", "share_link"], "on", 1, with_deps=True)

    def test_mylist_request_sent_kids(self):
        a, _ = movie(self.hub.db, "סרט")
        self.hub.movies.personal.mark(2, a, "list", True)
        for cmd in ("/mylist", "/request משהו שאין", "/sent", "/kids 5-8"):
            asyncio.run(self.bot.on_message({"chat": {"id": 2, "type": "private"}, "from": {"id": 2, "first_name": "x"}, "text": cmd, "message_id": 1}))
        txt = str(self.hub.tg.sent) + str(self.hub.tg.calls)
        self.assertIn("הרשימה שלי", txt)
        self.assertIn("נרשם", txt)
        self.assertIn("מצב ילדים פעיל", txt)

    def test_inline(self):
        movie(self.hub.db, "הנוקמים")
        asyncio.run(self.bot.handle({"inline_query": {"id": "q1", "from": {"id": 2}, "query": "הנוקמים"}}))
        call = [c for c in self.hub.tg.calls if c[0] == "answerInlineQuery"][-1]
        self.assertEqual(call[1]["results"][0]["title"].split(" ", 1)[1].split(" (")[0], "הנוקמים")


if __name__ == "__main__":
    unittest.main()
