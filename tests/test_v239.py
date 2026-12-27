"""2.39.0: every TMDB genre (א), a fast catalog (ב), the adult module (ט), smart posts (ח), sending the whole catalog
(ה), genre channels (ד), the scan banner (ו), Hebrew search and backups (ז), images (ג). No network: a fake TMDB."""
import asyncio
import json
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import features, vault as V  # noqa: E402
from app.movies import genres as G  # noqa: E402
from app.movies import adult as A  # noqa: E402
from app.movies import fastpool as FP  # noqa: E402
from app import vp_format as F  # noqa: E402
from tests.mock_tmdb import MockTMDB  # noqa: E402
from tests.test_features import make_hub  # noqa: E402
from tests.test_v234 import TG, add_title, hub_with_vault  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
OWNER = "yy15yy26"


def run(c):
    return asyncio.run(c)


def tmdb_hub(mock_tmdb=None, vault=False):
    hub = hub_with_vault() if vault else make_hub()
    if not vault:
        hub.tg = TG()
    hub.router.client = mock_tmdb or MockTMDB()
    hub.movies.set_tmdb_key(KEY)
    return hub


def src(db, mid, quality, size=1000, season=0, episode=0, file_row=True, n=[0]):
    n[0] += 1
    i = 50000 + n[0]
    fr = 0
    if file_row:
        fr = db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(5,?,?,?,?,?,?,?)",
                  (i, f"F{i}", f"U{i}", "video", f"f{i}.mkv", size, int(time.time())))
    return db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, f"g:-1001:{i}", "grp", -1001, i, fr, f"x.{quality}.mkv", size, quality,
                                                     season, episode, time.time()))


class Fast:
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()

    def tearDown(self):
        self._gap.stop()


# ================================================================================================ א: genres
class GenreTests(unittest.TestCase):
    def tearDown(self):
        from app.movies import tmdb_genres
        G.NAMES.pop(10999, None)
        G.NAMES.pop(10998, None)
        G.NAMES.update({k: v for k, v in G.BASE_NAMES.items()})
        G.ALL_TMDB[:] = list(G.STATIC_TMDB)
        _ = tmdb_genres

    def test_27_unique_genres_fetched_and_kept(self):
        tm = MockTMDB()
        hub = tmdb_hub(tm)
        r = run(hub.genre_sync.refresh("test"))
        self.assertEqual(r["total"], 27)                                   # 19 + 16 with the overlap
        self.assertEqual(len(G.ALL_TMDB), 27)
        self.assertEqual(sum(1 for p in tm.paths if p.startswith("/genre/")), 4)          # 4 requests (he/en × movie/tv)
        for g in (10759, 10765, 10768):
            self.assertIn(g, G.ALL_TMDB)
        self.assertEqual(G.name(10765), "מדע בדיוני ופנטזיה")              # TMDB's Hebrew is English here: ours
        self.assertEqual(G.name(53), "מותחן")                              # TMDB's own Hebrew name wins
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM tmdb_genres")["c"], 27)
        self.assertEqual(G.from_tmdb([10759]), [10759, 28, 12])             # its own genre + the twins (old screens)

    def test_new_genre_appears_everywhere_and_rename(self):
        tm = MockTMDB()
        hub = tmdb_hub(tm)
        run(hub.genre_sync.refresh("t"))
        tm.extra_movie_genres[10999] = ("ז'אנר חדש", "New Genre")
        tm.renamed[18] = "דרמה נוגעת"
        r = run(hub.genre_sync.refresh("t"))
        self.assertEqual(r["added"], [10999])
        self.assertIn(18, r["renamed"])
        self.assertEqual(G.name(18), "דרמה נוגעת")
        self.assertIn(10999, G.ALL_TMDB)
        self.assertIn(10999, G.all_ids())                                  # the web genre list
        from app.adult_ui import AdultUI
        ui = AdultUI(hub, SimpleNamespace(_send=mock.AsyncMock()))
        self.assertIn(10999, [g["id"] for g in ui.genre_list(1, show_empty=True)])    # the bot's genres screen
        self.assertNotIn(10999, [g["id"] for g in ui.genre_list(1)])                  # empty: hidden behind the switch
        self.assertEqual(G.hashtag(G.name(10999)), "#זאנר_חדש")

    def test_self_heal_unknown_genre(self):
        tm = MockTMDB()
        hub = tmdb_hub(tm)
        run(hub.genre_sync.refresh("t"))
        mid, _ = add_title(hub.db, "משהו")
        hub.db.x("UPDATE movies SET tmdb_genre_ids='[10998]' WHERE id=?", (mid,))
        tm.extra_movie_genres[10998] = ("חדש לגמרי", "Brand New")

        async def go():
            G.from_tmdb([10998])                                           # TMDB gave an id we do not know
            await asyncio.sleep(0)
            await hub.genre_sync._heal
        run(go())
        self.assertIn(10998, G.NAMES)
        self.assertTrue(hub.db.one("SELECT 1 FROM movie_genres WHERE movie_id=? AND genre=10998", (mid,)))

    def test_raw_genre_ids_and_no_ceilings(self):
        tm = MockTMDB()
        tm.add("Show X", id=77, title="שואו", original_title="Show X", year=2015, kind="series", genre_ids=[10765, 18])
        hub = tmdb_hub(tm)
        hub.db.x("INSERT INTO movies(key,type,title,title_en,year,added,n_sources) VALUES('series:show x','series','Show X','Show X',2015,1,1)")
        run(hub.movies.enrich())
        m = hub.db.one("SELECT * FROM movies WHERE tmdb_id=77")
        self.assertEqual(json.loads(m["tmdb_genre_ids"]), [10765, 18])
        gs = {r["genre"] for r in hub.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (m["id"],))}
        self.assertTrue({10765, 878, 14, 18} <= gs)
        hub.vault_posts.add_mirror = mock.AsyncMock()
        hub.db.x("INSERT INTO genre_mirrors(chat_id,title,genres,forum,topics,added) VALUES(-5,'x','[]',0,'{}',1)")
        hub.vault_posts.set_mirror_genres(-5, list(range(1, 21)))
        self.assertEqual(len(hub.vault_posts.mirrors()[0]["genres"]), 20)  # was cut to 12
        hub.account.set_genres(2, list(range(1, 21))) if features.on("genre_prefs") else None

    def test_hidden_genres_still_work(self):
        hub = make_hub()
        hidden = hub.restrict.hidden_genres(5)
        self.assertIn(G.ADULT_ID, hidden)
        self.assertTrue(set(G.ADULT_IDS) <= hidden)

    def test_custom_categories_moved_out_of_91001(self):
        make_hub()
        self.assertIn(92001, G.CUSTOM)                                     # "חרדי" (was 91001, now the adult module's)
        self.assertNotIn(91001, G.CUSTOM)
        self.assertEqual(G.name(91001), "🔞 מבוגרים")


# ================================================================================================ ב: speed tools
class SpeedToolTests(unittest.TestCase):
    def test_token_bucket_waits_exact_retry_after_then_grows(self):
        clock = [0.0]
        slept = []

        async def sleep(s):
            slept.append(s)
            clock[0] += s
        b = FP.TokenBucket(40, burst=40, clock=lambda: clock[0], sleep=sleep)
        wait = b.too_many(7)
        self.assertEqual(wait, 7.0)
        self.assertLess(b.rate, 40)
        run(b.acquire())
        self.assertAlmostEqual(sum(slept), 7.0, places=3)                 # exactly as long as asked (no fixed sleep)
        for _ in range(4):
            clock[0] += 6
            b._refill(clock[0])
        self.assertEqual(b.rate, 40)                                        # grows back after quiet time

    def test_adaptive_limit_halves_on_flood_and_grows(self):
        lim = FP.AdaptiveLimit(start=4, ceiling=4, grow_after=2)
        lim.flood(0)
        self.assertEqual(lim.n, 2)

        async def go():
            for _ in range(4):
                lim.success()
        run(go())
        self.assertEqual(lim.n, 4)

    def test_pool_runs_all_and_cancel_is_immediate(self):
        seen = []

        async def work(i):
            await asyncio.sleep(0.01)
            seen.append(i)
        self.assertEqual(run(FP.run_pool(range(50), work, workers=10)), 50)

        async def slow(i):
            await asyncio.sleep(10)

        async def go():
            t = asyncio.create_task(FP.run_pool(range(30), slow, workers=30))
            await asyncio.sleep(0.05)
            t0 = time.monotonic()
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
            return time.monotonic() - t0
        self.assertLess(run(go()), 0.5)

    def test_meter_rate_and_eta(self):
        clock = [0.0]
        m = FP.Meter("שלב", 1000, clock=lambda: clock[0])
        for _ in range(10):
            clock[0] += 1
            m.add(10)
        self.assertAlmostEqual(m.rate(), 10.0)
        self.assertIn("שלב", m.text())
        self.assertIn("(10%)", m.text())
        self.assertIn("נותרו", m.text())


class EnrichPoolTests(unittest.TestCase):
    def test_dedupe_and_429_and_negative_cache(self):
        tm = MockTMDB()
        tm.add("Inception", id=27205, title="התחלה", original_title="Inception", year=2010, genre_ids=[28, 878])
        hub = tmdb_hub(tm)
        db = hub.db
        for i in range(3):                                                 # the same title from 3 groups
            db.x("INSERT INTO movies(key,type,title,title_en,year,added,n_sources) VALUES(?,?,?,?,?,?,1)",
                 (f"movie:inc{i}", "movie", "Inception", "Inception", 2010, time.time()))
        db.x("INSERT INTO movies(key,type,title,title_en,year,added,n_sources) VALUES('movie:zz','movie','Nothing Here','Nothing Here',2001,1,1)")
        tm.force_429 = 2                                                   # TMDB says "slow down" twice
        res = run(hub.movies.enrich())
        self.assertEqual(res["found"], 3)
        self.assertEqual(res["merged"], 2)
        searches = [p for p in tm.paths if p.startswith("/search/movie")]
        self.assertLessEqual(len([u for u in tm.calls if "query=Inception" in u]), 2 + 2)   # one question (+ the two 429s)
        self.assertTrue(db.one("SELECT 1 FROM tmdb_neg"))                   # the miss is remembered
        m = db.one("SELECT * FROM movies WHERE tmdb_id=27205")
        self.assertEqual(m["logo"], "/logo.png")                            # (ג) the logo came in the same details call
        self.assertEqual(json.loads(m["countries"]), ["US"])
        self.assertTrue(hub.movies.personal.extra_cached(m["id"])["cast"])   # cast cached: no extra call for posts
        n = len(searches)
        db.x("UPDATE movies SET enriched=0 WHERE title='Nothing Here'")
        run(hub.movies.enrich())
        self.assertEqual(len([p for p in tm.paths if p.startswith("/search/movie")]), n)    # not asked again


class ScanTests(unittest.TestCase):
    def setUp(self):
        # the server has Telethon: its real filters would make two marks (pv, doc). The fake clients here read
        # one list, so the scan uses the single mark ("all") as it does without Telethon
        p = mock.patch.dict(sys.modules, {"telethon.tl.types": None})
        p.start()
        self.addCleanup(p.stop)

    def make(self, n=1000, crash_at=None, flood_at=None):
        from app.tguser import manager as M
        hub = make_hub()
        tgu = hub.tguser
        state = {"min_ids": [], "crash": crash_at, "flood": flood_at}

        class Flood(Exception):
            seconds = 5
        Flood.__name__ = "FloodWaitError"

        class Client:
            def iter_messages(self, ent, filter=None, min_id=0, reverse=False, wait_time=None, limit=None):
                state["min_ids"].append((min_id, reverse, wait_time))

                async def gen():
                    for i in range(min_id + 1, n + 1):
                        if state["crash"] == i:
                            state["crash"] = None
                            raise RuntimeError("crash")
                        if state["flood"] == i:
                            state["flood"] = None
                            raise Flood()
                        yield SimpleNamespace(id=i, date=__import__("datetime").datetime(2024, 1, 1), message="", text="",
                                              sender_id=1, sender=None, reply_to_msg_id=None, action=None, photo=None, voice=None,
                                              audio=None, sticker=None, poll=None, video=True, document=None, media=None,
                                              file=SimpleNamespace(name=f"M{i}.2020.mkv", size=900 * 2**20, mime_type="video/x-matroska",
                                                                   duration=5400), grouped_id=None)
                return gen()
        tgu.client = mock.AsyncMock(return_value=Client())
        tgu.peer = mock.AsyncMock(return_value=object())
        from app.tguser import store as tgstore
        tgstore.upsert_group(hub.db, -77, "g")
        _ = M
        return hub, tgu, state

    def test_no_wait_reverse_and_checkpoint_resume(self):
        hub, tgu, st = self.make(1000, crash_at=650)
        tgu.CHECKPOINT_EVERY = 1
        with self.assertRaises(Exception):
            run(tgu.scan_media(-77))
        mark = int(hub.db.meta_get("media_scan:-77:all", "0"))
        self.assertGreaterEqual(mark, 600)                                 # saved along the way, not only at the end
        self.assertEqual(st["min_ids"][0], (0, True, 0))                   # oldest first, no 1-second wait
        run(tgu.scan_media(-77))
        self.assertEqual(st["min_ids"][-1][0], mark)                       # went on from the checkpoint
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM tg_messages WHERE chat_id=-77")["c"], 1000)

    def test_flood_wait_asks_the_limiter(self):
        hub, tgu, st = self.make(300, flood_at=150)
        waits = []

        async def nap(s):
            waits.append(s)
        got = []
        run(tgu.scan_media(-77, sleep=nap, on_flood=lambda s: got.append(s) or s))
        self.assertEqual(got, [5])
        self.assertEqual(waits, [6.0])                                     # exactly as asked (+1)

    def test_groups_scanned_in_parallel(self):
        hub = make_hub()
        from app.tguser import store as tgstore
        for i in range(6):
            tgstore.upsert_group(hub.db, -100 - i, f"g{i}")
        live = {"now": 0, "max": 0}

        async def scan_media(cid, progress=None, sleep=None, on_flood=None):
            live["now"] += 1
            live["max"] = max(live["max"], live["now"])
            await asyncio.sleep(0.05)
            live["now"] -= 1
            return 0
        hub.tguser.configured = lambda: True
        hub.tguser.scan_media = scan_media
        run(hub.movies.run_all(scan=True, ai=False))
        self.assertGreater(live["max"], 1)                                 # groups together, not one after the other
        self.assertLessEqual(live["max"], 4)


# ================================================================================================ ט: the adult module
def adult_hub(vault=True):
    tm = MockTMDB()
    hub = tmdb_hub(tm, vault=vault)
    return hub, tm


class FakeBot:
    def __init__(self):
        self.screens = []

    async def _send(self, chat, text, **kw):
        self.screens.append((chat, text, kw.get("reply_markup")))
        return 1


ME = {"id": 777, "username": OWNER}
OTHER_ADMIN = {"id": 1, "username": "mainadmin"}


class AdultAccessTests(unittest.TestCase):
    def test_1_visible_by_username_only(self):
        self.assertTrue(A.visible({"from": {"username": "YY15yy26"}}))
        self.assertTrue(A.visible({"from": {"username": "@yy15YY26"}}))
        self.assertFalse(A.visible({"from": OTHER_ADMIN}))                 # the main admin: no
        self.assertFalse(A.visible(None))
        self.assertFalse(A.visible({"from": {"id": 5}}))                   # no username
        with mock.patch.dict(os.environ, {"ADULT_USERNAME": "someone"}):
            self.assertFalse(A.visible({"from": ME}))
            self.assertTrue(A.visible({"from": {"username": "Someone"}}))

    def test_2_genre_only_for_him_and_last(self):
        from app.adult_ui import AdultUI
        hub, _tm = adult_hub(vault=False)
        add_title(hub.db, "סרט")
        hub.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(1,18)")
        bot = FakeBot()
        ui = AdultUI(hub, bot)
        run(ui.genres_screen(1, 1, frm=OTHER_ADMIN))
        data = [b["callback_data"] for r in bot.screens[-1][2]["inline_keyboard"] for b in r]
        self.assertNotIn("adl:h", data)                                    # not grey: not there at all
        run(ui.genres_screen(777, 777, frm=ME))
        rows = bot.screens[-1][2]["inline_keyboard"]
        self.assertEqual([b["callback_data"] for b in rows[-2]], ["adl:h"])  # last, alone (before "back")
        self.assertNotIn(G.ADULT_PARENT, [g["id"] for g in ui.genre_list(1, True)])

    def test_3_callback_gate(self):
        from app.adult_ui import AdultUI
        hub, _tm = adult_hub(vault=False)
        ui = AdultUI(hub, FakeBot())
        hub.adult.page = mock.Mock(side_effect=AssertionError("no fetching for him"))
        run(ui.callback({"id": "cb1", "from": OTHER_ADMIN, "data": "adl:r:core:0:0", "message": {"chat": {"id": 1}, "message_id": 3}}))
        ans = [p for m, p in hub.tg.calls if m == "answerCallbackQuery"]
        self.assertEqual(ans[-1]["text"], "אין הרשאה")
        hub.adult.page.assert_not_called()

    def test_command_blocked_for_others(self):
        from app.adult_ui import AdultUI
        hub, _tm = adult_hub(vault=False)
        bot = FakeBot()
        ui = AdultUI(hub, bot)
        run(ui.command(1, 1, OTHER_ADMIN))
        self.assertEqual(bot.screens[-1][1], "הפקודה הזו חסומה.")
        run(ui.command(777, 777, ME))
        self.assertTrue(any("🔞 מבוגרים" in t for _c, t, _k in hub.tg.sent))


class AdultDataTests(unittest.TestCase):
    def test_4_exact_names_only(self):
        hub, tm = adult_hub(vault=False)
        tm.keywords = {"erotic": [{"id": 9, "name": "erotica"}, {"id": 5, "name": "Erotic"}],
                       "sex": [{"id": 6, "name": "sex scene"}], "nudity": []}
        r = run(hub.adult.resolve_keywords(seed={"core": ["erotic", "sex"], "nude": ["nudity"]}))
        self.assertEqual(r["resolved"], 1)
        self.assertEqual([k["id"] for k in hub.adult.keywords()], [5])
        self.assertEqual({m["name"] for m in hub.adult.misses()}, {"sex", "nudity"})

    def test_5_merge_and_cert_only_goes_to_parent(self):
        hub, tm = adult_hub(vault=False)
        ad = hub.adult
        ad.merge([{"id": 100, "title": "A", "adult": True}], "core", by_cert=False)
        ad.merge([{"id": 100, "title": "A"}], "fetish", by_cert=True)
        ad.merge([{"id": 200, "title": "B"}], "", by_cert=True)            # strategy 3: certification only
        rows = {r["tmdb_id"]: r for r in hub.db.q("SELECT * FROM adult_titles")}
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[100]["tiers"], "core,fetish")
        self.assertEqual((rows[100]["by_flag"], rows[100]["by_cert"]), (1, 1))
        self.assertEqual(rows[200]["tiers"], "")
        mid, _ = add_title(hub.db, "B", tmdb_id=200)
        self.assertFalse(ad.classify(mid))                                 # 2.51.3 adult_strict: an age rating alone is not adult
        with mock.patch("app.features.on", side_effect=lambda k: k != "adult_strict"):
            self.assertTrue(ad.classify(mid))                              # without it: as before
        gs = {r["genre"] for r in hub.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,))}
        self.assertEqual(gs & set(G.ADULT_IDS), {G.ADULT_PARENT})          # the parent, no category

    def test_6_or_with_pipe(self):
        self.assertEqual(A.with_keywords([1, 2, 3]), "1|2|3")
        hub, tm = adult_hub(vault=False)
        hub.db.x("INSERT INTO adult_keywords(id,name_en,tier,enabled) VALUES(11,'erotic','core',1),(12,'sex','core',1)")
        tm.discover = lambda q: [{"id": 300, "title": "X", "popularity": 5}]
        c = run(hub.adult.refresh_titles("core"))
        self.assertEqual(set(c), {1, 2, 3, 4})
        disc = [u for u in tm.calls if "/discover/movie" in u]
        self.assertEqual(len(disc), 4 * 3)                                 # 4 strategies × 3 pages
        self.assertTrue(all("include_adult=true" in u for u in disc))
        self.assertTrue(any("with_keywords=11%7C12" in u for u in disc))   # "|" (OR), never ","
        self.assertFalse(any("with_keywords=11%2C12" in u for u in disc))
        self.assertFalse(any("region=" in u for u in disc))
        self.assertTrue(any("with_genres=10749" in u for u in disc))
        self.assertTrue(any("certification_country=IL" in u and "certification=18" in u for u in disc))

    def test_cert_falls_back_to_us(self):
        hub, tm = adult_hub(vault=False)
        hub.db.x("INSERT INTO adult_keywords(id,name_en,tier,enabled,added_at) VALUES(11,'erotic','core',1,'x')")
        hub.db.meta_set(A.KW_AT_META, str(time.time()))
        tm.discover = lambda q: ([{"id": 1, "title": "few"}] if q.get("certification_country") == "IL" else
                                 [{"id": 500 + int(q.get("page", 1)), "title": "us"}])
        r = run(hub.adult.refresh_all())
        self.assertEqual(r["cert"], "US/R")
        self.assertEqual(hub.db.meta_get(A.CERT_META), "US")

    def test_8_empty_page_is_clean(self):
        from app.adult_ui import AdultUI
        hub, _tm = adult_hub(vault=False)
        ui = AdultUI(hub, FakeBot())
        run(ui.results(777, {"message_id": 9, "chat": {"id": 777}}, "core", 3, 0))
        sent = [p for m, p in hub.tg.calls if m == "editMessageText"]
        self.assertEqual(sent[-1]["text"], "אין תוצאות בעמוד הזה")
        self.assertEqual(sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "adl:h")

    def test_results_twenty_a_page_with_poster(self):
        from app.adult_ui import AdultUI
        hub, _tm = adult_hub(vault=False)
        hub.adult.merge([{"id": i, "title": f"T{i}", "poster_path": "/p.jpg", "popularity": 100 - i} for i in range(1, 26)],
                        "core", by_cert=False)
        ui = AdultUI(hub, FakeBot())
        run(ui.results(777, None, "core", 0, 0))
        ph = [p for m, p in hub.tg.calls if m == "sendPhoto"][-1]
        self.assertTrue(ph["photo"].endswith("/w500/p.jpg"))
        self.assertIn("1/20", ph["caption"])
        self.assertIn("עמוד 1/2", ph["caption"])
        nav = ph["reply_markup"]["inline_keyboard"][0]
        self.assertEqual(nav[0]["callback_data"], "adl:e:first")          # still a button on the first one
        run(ui.callback({"id": "c", "from": ME, "data": "adl:e:first", "message": {"chat": {"id": 777}}}))
        self.assertEqual([p for m, p in hub.tg.calls if m == "answerCallbackQuery"][-1]["text"], "זה הכותר הראשון")

    def test_empty_category_falls_back_to_parent_with_warning(self):
        from app.adult_ui import AdultUI
        hub, _tm = adult_hub(vault=False)
        hub.adult.merge([{"id": 1, "title": "T1"}], "core", by_cert=False)
        mk = AdultUI(hub, FakeBot())._home_markup()
        labels = [b["text"] for r in mk["inline_keyboard"] for b in r]
        self.assertIn("ארוטי", labels)
        self.assertIn("⚠️ פטיש", labels)
        self.assertTrue(hub.adult.page("fetish")["fallback"])

    def test_9_refresh_does_not_duplicate_or_delete(self):
        hub, tm = adult_hub(vault=False)
        tm.keywords = {"erotic": [{"id": 5, "name": "erotic"}], "nudity": [{"id": 7, "name": "nudity"}]}
        seed = {"core": ["erotic"], "nude": ["nudity"]}
        run(hub.adult.resolve_keywords(seed=seed))
        run(hub.adult.resolve_keywords(seed=seed))
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM adult_keywords")["c"], 2)
        tm.keywords["nudity"] = []                                         # gone from TMDB
        run(hub.adult.resolve_keywords(seed=seed, refresh=True))
        rows = {r["id"]: r["enabled"] for r in hub.db.q("SELECT id, enabled FROM adult_keywords")}
        self.assertEqual(rows, {5: 1, 7: 0})                                # marked, never deleted

    def test_never_the_general_adult_keyword(self):
        from app.movies.adult_seed import SEED
        self.assertNotIn("adult", [n for v in SEED.values() for n in v])
        self.assertEqual(list(SEED), A.TIERS)
        self.assertEqual(len(SEED), 6)


class AdultVaultTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub, self.tm = adult_hub(vault=True)
        from app.bot import Bot
        self.bot = Bot(self.hub)
        self.hub.tg = self.bot.tg = self.hub.tg
        self.ui = self.bot.adult_ui
        self.ui.tg = self.hub.tg

    def upd(self, who, chat_type="supergroup", forum=True, cid=-3003):
        return {"chat": {"id": cid, "type": chat_type, "title": "המחסן", "is_forum": forum}, "from": who,
                "new_chat_member": {"status": "administrator", "can_post_messages": True}}

    def asked(self):
        return [t for _c, t, _k in self.hub.tg.sent if "האם" in t and "המחסן שלי" in t]

    def test_10_question_only_for_him(self):
        run(self.hub.vault_posts.on_my_chat_member(self.upd(OTHER_ADMIN)))
        self.assertEqual(self.asked(), [])
        run(self.hub.vault_posts.on_my_chat_member(self.upd(ME)))
        self.assertEqual(len(self.asked()), 1)
        run(self.bot.stores.on_my_chat_member(self.upd(ME, "channel", cid=-4004)))
        self.assertEqual(len(self.asked()), 2)                              # a channel too

    def test_11_group_without_topics_is_not_saved(self):
        orig = self.hub.tg.call

        async def call(method, **p):
            if method == "getChat":
                return {"id": -3003, "type": "supergroup", "title": "g", "is_forum": False}
            return await orig(method, **p)
        self.hub.tg.call = call
        run(self.ui.vault_answer({"id": "c", "from": ME, "message": {"chat": {"id": 777}}}, "vy", -3003))
        self.assertIsNone(self.hub.adult.vault())
        last = self.hub.tg.sent[-1]
        self.assertIn("הפעל נושאים", last[1])
        self.assertEqual(last[2]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "adl:vc:-3003")

    def forum(self, manage=True):
        orig = self.hub.tg.call
        n = [500]

        async def call(method, **p):
            self.hub.tg.calls.append((method, p)) if method in ("createForumTopic", "getChatMember") else None
            if method == "getChat":
                return {"id": p["chat_id"], "type": "supergroup", "title": "פורום", "is_forum": True}
            if method == "getMe":
                return {"id": 999, "username": "hubbot"}
            if method == "getChatMember":
                return {"status": "administrator", "can_manage_topics": manage, "can_post_messages": True}
            if method == "createForumTopic":
                n[0] += 1
                return {"message_thread_id": n[0]}
            return await orig(method, **p)
        self.hub.tg.call = call

    def test_forum_vault_seven_topics_and_routing_13(self):
        self.forum()
        run(self.ui.vault_answer({"id": "c", "from": ME, "message": {"chat": {"id": 777}}}, "vy", -3003))
        v = self.hub.adult.vault()
        self.assertEqual(v["chat_type"], "supergroup")
        self.assertEqual(set(v["topics"]), {"general", *A.TIERS})          # 91001 + 91011-91016
        names = [p["name"] for m, p in self.hub.tg.calls if m == "createForumTopic"]
        self.assertEqual(names[0], "🔞 מבוגרים · כללי")
        mid, _ = add_title(self.hub.db, "Hot", tmdb_id=900)
        self.hub.adult.merge([{"id": 900, "title": "Hot"}], "fetish", by_cert=False)
        self.hub.adult.merge([{"id": 900, "title": "Hot"}], "core", by_cert=False)
        self.hub.adult.classify(mid)
        self.assertEqual(self.hub.adult.thread_for(mid), v["topics"]["core"])     # once, to the first category by order
        n = run(self.hub.vault_posts.place_title("a", mid))
        self.assertEqual(n, 1)
        photo = [p for m, p in self.hub.tg.calls if m == "sendPhoto" and p["chat_id"] == -3003][-1]
        self.assertEqual(photo["message_thread_id"], v["topics"]["core"])
        self.assertIn("#מבוגרים", photo["caption"])
        self.assertEqual(run(self.hub.vault_posts.place_title("v", mid)), 0)        # never in a public target

    def test_12_channel_vault_without_topics(self):
        self.forum()
        orig = self.hub.tg.call

        async def call(method, **p):
            if method == "getChat":
                return {"id": p["chat_id"], "type": "channel", "title": "ערוץ"}
            return await orig(method, **p)
        self.hub.tg.call = call
        run(self.ui.vault_answer({"id": "c", "from": ME, "message": {"chat": {"id": 777}}}, "vy", -4004))
        v = self.hub.adult.vault()
        self.assertEqual((v["chat_type"], v["topics"]), ("channel", {}))
        self.assertFalse([p for m, p in self.hub.tg.calls if m == "createForumTopic"])
        mid, _ = add_title(self.hub.db, "Hot", tmdb_id=901)
        self.hub.adult.merge([{"id": 901, "title": "Hot"}], "nude", by_cert=False)
        self.hub.adult.classify(mid)
        run(self.hub.vault_posts.place_title("a", mid))
        heads = [p["text"] for m, p in self.hub.tg.calls if m == "sendMessage" and p.get("chat_id") == -4004]
        self.assertTrue(any("עירום" in t for t in heads))                   # the category's header in the stream

    def test_14_new_vault_replaces_old(self):
        self.hub.adult.set_vault(-1, "channel", "ישן", {})
        prev = self.hub.adult.set_vault(-2, "channel", "חדש", {})
        self.assertEqual(prev["title"], "ישן")
        self.assertEqual(self.hub.db.one("SELECT COUNT(*) c FROM adult_vault")["c"], 1)
        self.assertEqual(self.hub.adult.vault()["chat_id"], -2)

    def test_7_adult_skipped_without_vault_and_sent_with_one(self):
        mid, _ = add_title(self.hub.db, "Hot", tmdb_id=902)
        self.hub.adult.merge([{"id": 902, "title": "Hot"}], "core", by_cert=False)
        self.hub.adult.classify(mid)
        add_title(self.hub.db, "Normal")
        cs = self.hub.catalog_send
        mids, adult = cs.candidates("v")
        self.assertEqual(adult, 1)
        self.assertNotIn(mid, mids)
        self.assertEqual(self.hub.adult.route(mid), "skip")
        self.assertIn("אין מחסן", cs.text("v") if cs.plan("v") else "דולגו · אין מחסן")
        self.hub.adult.set_vault(-4004, "channel", "ערוץ", {})
        self.assertEqual(self.hub.adult.route(mid), "vault")
        self.assertGreater(run(self.hub.vault_posts.place_title("a", mid)), 0)


# ================================================================================================ ח: smart posts
class SmartPostTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub, self.tm = adult_hub(vault=True)
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})
        self.hub.movies.set_store(-6006, "ערוץ המחסן")                    # the storage channel: the stream layout
        self.db.meta_set("vp:store_channel", "1")

    def copies(self, chat):
        return [p for m, p in self.tg.calls if m in ("copyMessage", "copyMessages") and p["chat_id"] == chat]

    def test_a_lowest_quality_first_unknown_first(self):
        mid, _ = add_title(self.db, "Q", quality="1080p")
        for q, size in (("", 5), ("240p", 9), ("4K", 1), ("720p", 3), ("240p", 2)):
            src(self.db, mid, q, size)
        run(self.vp.place_title("v", mid))
        order = [c["caption"].split("\n")[1] if "\n" in c["caption"] else "" for c in self.copies(-1009)]
        qs = [r["quality"] for r in self.db.q("SELECT s.quality FROM vp_files f JOIN movie_sources s ON s.id=f.source_id "
                                                "WHERE f.tkey='v' ORDER BY f.msg_id")]
        self.assertEqual(qs, ["", "240p", "240p", "720p", "1080p", "4K"])  # unknown first, then 240p (smaller first) ... 4K
        sizes = [r["size"] for r in self.db.q("SELECT s.size FROM vp_files f JOIN movie_sources s ON s.id=f.source_id "
                                                "WHERE f.tkey='v' AND s.quality='240p' ORDER BY f.msg_id")]
        self.assertEqual(sizes, [2, 9])
        self.assertFalse(self.vp.out_of_order("v", mid))
        _ = order

    def test_b_hashtags_are_clean(self):
        self.assertEqual(G.hashtag("מדע בדיוני"), "#מדע_בדיוני")
        self.assertEqual(G.hashtag("מלחמה ופוליטיקה"), "#מלחמה_ופוליטיקה")
        self.assertEqual(G.hashtag("סרט ״מיוחד״ - 2"), "#סרט_מיוחד_2")
        self.assertEqual(G.hashtag("Sci-Fi & Fantasy"), "#Sci_Fi_Fantasy")
        mid, _ = add_title(self.db, "Space")
        self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,878),(?,53)", (mid, mid))
        cap, _ = self.vp.smart_caption(self.vp.target("v"), dict(self.db.one("SELECT * FROM movies WHERE id=?", (mid,))), None, 0, [])
        self.assertIn(G.hashtag(G.name(53)), cap)
        self.assertIn("#מדע_בדיוני", cap)

    def test_c_collection_three_movies_in_release_order(self):
        features.Flags  # (the switch is on by default)
        ids = []
        for i, (t, y) in enumerate((("Step Up 3", 2010), ("Step Up", 2006), ("Step Up 2", 2008)), 1):
            mid, _ = add_title(self.db, t, year=y, tmdb_id=1000 + y)
            self.db.x("INSERT INTO movie_extra(movie_id,data,fetched) VALUES(?,?,?)",
                      (mid, json.dumps({"collection": {"id": 55, "name": "Step Up"}, "cast": []}), time.time()))
            ids.append(mid)
        self.db.meta_set("coll:55", json.dumps([1000 + 2006, 1000 + 2008, 1000 + 2010, 1000 + 2014]))   # 4 on TMDB, 3 here
        self.vp._coll_cache = (0, {}, {})
        run(self.vp.place_title("c", ids[0]))
        banners = [p for m, p in self.tg.calls if m == "sendPhoto" and p["chat_id"] == -6006]
        caps = [b["caption"] for b in banners]
        self.assertEqual(len(caps), 3)                                      # a block (and a logo) for every movie
        self.assertIn("Step Up</b>", caps[0])
        self.assertIn("(1/4)", caps[0])
        self.assertIn("(2/4)", caps[1])
        self.assertIn("(3/4)", caps[2])                                     # numbered by the whole collection
        self.assertIn("#Step_Up", caps[0])
        seq = [(m, p) for m, p in self.tg.calls if p.get("chat_id") == -6006 and m in ("sendPhoto", "copyMessage")]
        self.assertEqual([m for m, _ in seq], ["sendPhoto", "copyMessage"] * 3)    # logo 1 → files 1 → logo 2 → ...

    def test_d_series_seasons_in_order(self):
        mid, _ = add_title(self.db, "Show", "series", ((3, 1), (1, 2), (2, 1), (1, 1)), tmdb_id=4242)
        self.tm.add("show", id=4242, title="Show", kind="series", year=2010)
        run(self.vp.place_title("c", mid))
        seq = []
        for m, p in self.tg.calls:
            if p.get("chat_id") != -6006:
                continue
            if m == "sendPhoto" and "עונה" in p.get("caption", ""):
                seq.append(("S", p["caption"].split("עונה ")[1][0]))
            elif m == "copyMessage":
                seq.append(("E", p["caption"].split("\n")[1][:6]))
        self.assertEqual(seq, [("S", "1"), ("E", "S01E01"), ("E", "S01E02"), ("S", "2"), ("E", "S02E01"), ("S", "3"), ("E", "S03E01")])

    def test_e_caption_never_over_1024(self):
        m = {"id": 1, "title": "א" * 40, "title_en": "B" * 40, "year": 2000, "rating": 7.1, "type": "movie", "runtime": 100}
        cap, over = F.build_caption(m, genres=[], tags="#א " * 20, countries=["ארצות הברית"] * 3, cast=["שחקן"] * 5, overview="מילה " * 400)
        self.assertLessEqual(F.visible_len(cap), 1024)
        self.assertTrue(over)                                               # the long overview: its own message
        cap2, over2 = F.build_caption(m, genres=[], tags="", countries=[], cast=[], overview="מילה " * 140)
        self.assertLessEqual(F.visible_len(cap2), 1024)
        self.assertTrue(cap2.endswith("…") or not over2)

    def test_f_new_file_rebuilds_the_block_at_the_end(self):
        mid, _ = add_title(self.db, "Movie", quality="1080p")
        run(self.vp.place_title("c", mid))
        old = self.vp._block_msgs("c", mid)
        src(self.db, mid, "480p")                                          # belongs BEFORE the 1080p
        self.tg.calls.clear()
        run(self.vp.place_title("c", mid))
        deleted = [x for m, p in self.tg.calls if m == "deleteMessages" for x in p["message_ids"]]
        self.assertTrue(set(old) <= set(deleted))
        new = self.vp._block_msgs("c", mid)
        self.assertGreater(min(new), max(old))                              # at the end of the channel
        qs = [r["quality"] for r in self.db.q("SELECT s.quality FROM vp_files f JOIN movie_sources s ON s.id=f.source_id "
                                                "WHERE f.tkey='c' ORDER BY f.msg_id")]
        self.assertEqual(qs, ["480p", "1080p"])

    def test_g_banner_chain(self):
        b = self.vp.banners
        m = dict(self.db.one("SELECT * FROM movies WHERE id=?", (add_title(self.db, "NoLogo")[0],)))
        m["logo"] = ""
        b.group_photo = mock.AsyncMock(return_value=F.card_bytes("x"))
        self.assertEqual(run(b.make({**m, "id": m["id"]}, True))[1], "group_photo")
        m2 = dict(self.db.one("SELECT * FROM movies WHERE id=?", (add_title(self.db, "NoLogo2")[0],)))
        b.group_photo = mock.AsyncMock(return_value=None)
        b.group_thumb = mock.AsyncMock(return_value=F.card_bytes("y"))
        self.assertEqual(run(b.make(m2, True))[1], "group_thumb")
        m3 = dict(self.db.one("SELECT * FROM movies WHERE id=?", (add_title(self.db, "NoLogo3")[0],)))
        b.group_thumb = mock.AsyncMock(return_value=None)
        data, srcname = run(b.make(m3, True))
        self.assertEqual(srcname, "text")
        self.assertTrue(data.startswith(b"\xff\xd8"))                      # a JPEG
        self.assertEqual(b.stats()["text"], 1)
        logo_m = {**m3, "id": m3["id"], "logo": "/logo.png", "backdrop": ""}
        b._get = mock.AsyncMock(side_effect=lambda path, size="": F.card_bytes("logo") if path == "/logo.png" else None)
        self.assertEqual(run(b.make(logo_m, True))[1], "tmdb_logo")

    def test_h_restricted_gets_no_group_picture(self):
        from app.restrict import ADULT as RADULT
        mid, _ = add_title(self.db, "R", rflags=RADULT)
        self.hub.tguser.configured = lambda: True
        self.hub.tguser.thumb = mock.AsyncMock(return_value=b"x")
        self.assertIsNone(run(self.vp.banners.group_photo(mid, public=True)))
        self.assertIsNone(run(self.vp.banners.group_thumb(mid, public=True)))

    def test_photo_candidates_from_the_group(self):
        db = self.db
        db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,kind,file_name,grouped_id,width,height) "
             "VALUES(-1,10,1,'d',5,'','video','Inception.mkv',77,0,0)")
        db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,kind,grouped_id,width,height) VALUES(-1,11,1,'d',5,'','photo',77,500,750)")
        db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,kind,width,height) VALUES(-1,9,1,'d',5,'התחלה 2010 מתורגם','photo',1280,720)")
        db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,kind,width,height) VALUES(-1,12,1,'d',6,'התחלה','photo',2000,2000)")
        row = dict(db.one("SELECT * FROM tg_messages WHERE msg_id=10"))
        c = F.photo_candidates(db, row, ["התחלה", "Inception"])
        self.assertEqual([x["msg_id"] for x in c], [9, 11])                # same album + same sender's captioned; not another sender

    def test_quality_dir_desc_option(self):
        self.hub.features.set_cfg("quality_order_dir", dir="desc")
        self.assertLess(F.quality_key({"quality": "4K"}), F.quality_key({"quality": "720p"}))
        self.hub.features.set_cfg("quality_order_dir", dir="asc")
        self.assertLess(F.quality_key({"quality": "720p"}), F.quality_key({"quality": "4K"}))

    def test_toc_pinned_and_edited(self):
        mid, _ = add_title(self.db, "אבא")
        mid2, _ = add_title(self.db, "Zed")
        run(self.vp.place_title("c", mid))
        run(self.vp.place_title("c", mid2))
        t = self.vp.target("c")
        run(self.vp.update_toc(t))
        self.assertTrue([p for m, p in self.tg.calls if m == "pinChatMessage" and p["chat_id"] == -6006])
        self.tg.calls.clear()
        add_title(self.db, "בית")
        run(self.vp.place_title("c", self.db.one("SELECT id FROM movies WHERE title='בית'")["id"]))
        run(self.vp.update_toc(t))
        self.assertTrue([p for m, p in self.tg.calls if m == "editMessageText" and "תוכן עניינים" in p.get("text", "")])
        text = [p for m, p in self.tg.calls if m == "editMessageText" and "תוכן עניינים" in p.get("text", "")][-1]["text"]
        self.assertLess(text.index("אבא"), text.index("בית"))
        self.assertLess(text.index("בית"), text.index("Zed"))               # א–ת, then A–Z


# ================================================================================================ ה: send everything
class SendAllTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub, _tm = adult_hub(vault=True)
        self.db = self.hub.db
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})

    def test_order_movies_then_series_by_genre_then_letters(self):
        from app import catalog_send as CS
        ids = {}
        for t, kind, g in (("Zorro", "movie", 28), ("אבא", "movie", 28), ("בית", "movie", 35), ("Alpha", "movie", 28),
                           ("סדרה", "series", 18), ("גשר", "movie", 18)):
            mid, _ = add_title(self.db, t, kind)
            self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,?)", (mid, g))
            ids[t] = mid
        self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,35)", (ids["Zorro"],))   # a second genre: still once
        order = CS.ordered(self.db, list(ids.values()))
        names = {v: k for k, v in ids.items()}
        self.assertEqual([names[i] for i in order], ["אבא", "Alpha", "Zorro", "בית", "גשר", "סדרה"])
        self.assertEqual(len(order), len(set(order)))

    def test_queue_pause_resume_cancel_and_restart(self):
        cs = self.hub.catalog_send
        for i in range(5):
            add_title(self.db, f"T{i}")

        real = self.hub.vault_posts.place_title

        async def slow(tkey, mid, bridge=False):
            await asyncio.sleep(0.05)
            return await real(tkey, mid, bridge=bridge)

        async def go():
            self.hub.vault_posts.place_title = slow
            cs.start("v", "genre", 7)
            await asyncio.sleep(0.07)
            cs.set_state("v", "paused")
            await asyncio.sleep(0.1)
            self.hub.vault_posts.place_title = real
            return cs.plan("v")
        p = run(go())
        self.assertEqual(p["state"], "paused")
        self.assertEqual(p["total"], 5)
        left = cs.left("v")
        self.assertGreater(left, 0)
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM vp_queue WHERE tkey='v' AND prio=-1")["c"], left)
        self.assertFalse(run(self.hub.vault_posts.run_queue(limit=50)).get("titles"))   # the background queue leaves them
        from app.catalog_send import CatalogSend
        cs2 = CatalogSend(self.hub)                                         # "after a restart"
        self.db.x("UPDATE send_plans SET state='running'")

        async def go2():
            cs2.resume_all()
            await cs2.tasks["v"]
        run(go2())
        self.assertEqual(cs2.plan("v")["state"], "done")
        self.assertEqual(cs2.plan("v")["done"] + cs2.plan("v")["skipped"], 5)
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM vp_posts WHERE tkey='v'")["c"], 5)
        cs2.start("v", "genre", 7)                                          # all there already: skipped
        self.assertEqual(cs2.plan("v")["total"], 0)

    def test_estimate_is_real(self):
        from app.catalog_send import estimate
        mid, _ = add_title(self.db, "S", "series", ((1, 1), (1, 2), (2, 1)))
        e = estimate(self.hub, [mid])
        self.assertEqual(e["messages"], 1 + 2 + 3)                          # banner + 2 seasons + 3 files
        self.assertAlmostEqual(e["seconds"], 6 * 3.1)

    def test_429_waits_retry_after_exactly(self):
        from app.telegram import TGError
        vp = self.hub.vault_posts
        calls = []
        slept = []

        async def call(method, **p):
            calls.append(method)
            if len(calls) == 1:
                e = TGError(method, "Too Many Requests: retry after 7", 429)
                e.retry_after = 7
                raise e
            return {"message_id": 5}

        async def nap(s):
            slept.append(s)
        self.hub.tg.call = call
        with mock.patch("asyncio.sleep", nap):
            run(vp.send(-1009, "sendMessage", text="x"))
        self.assertEqual(slept[-1], 7.5)
        self.assertEqual(len(calls), 2)


# ================================================================================================ ד: a channel of genres
class GenreChannelTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub, _tm = adult_hub(vault=True)
        from app.bot import Bot
        self.bot = Bot(self.hub)
        self.db = self.hub.db

    def test_offer_button_and_cleanup(self):
        upd = {"chat": {"id": -7007, "type": "channel", "title": "ערוץ"}, "from": {"id": 1, "username": "x"},
               "new_chat_member": {"status": "administrator", "can_post_messages": True}}
        self.hub.cards.screen = mock.AsyncMock()
        run(self.bot.stores.on_my_chat_member(upd))
        rows = self.hub.cards.screen.call_args[0][2]
        self.assertIn("sc:gx:-7007", [b["callback_data"] for r in rows for b in r])
        self.hub.genre_channel.add(-7007, "ערוץ")
        self.assertTrue(self.hub.genre_channel.mirror(-7007))
        run(self.bot.stores.on_my_chat_member({**upd, "new_chat_member": {"status": "left"}}))
        self.assertIsNone(self.hub.genre_channel.mirror(-7007))

    def test_index_mode_is_edited_not_resent(self):
        gc = self.hub.genre_channel
        self.hub.bot_username = mock.AsyncMock(return_value="hubbot")
        for t in ("אבא", "בית"):
            mid, _ = add_title(self.db, t)
            self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,28)", (mid,))
        gc.add(-7007, "ערוץ")
        self.hub.vault_posts.set_mirror_genres(-7007, [28])
        self.assertIsNone(self.hub.vault_posts.target("m-7007"))           # index: never a per-title target
        run(gc.update_index(-7007))
        sent = [p for m, p in self.hub.tg.calls if m == "sendMessage" and p["chat_id"] == -7007]
        self.assertEqual(len(sent), 2)                                       # the genre post + the navigation
        self.assertIn("start=mv_", sent[0]["text"])
        mid, _ = add_title(self.db, "גשר")
        self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,28)", (mid,))
        self.hub.tg.calls.clear()
        run(gc.update_index(-7007))
        self.assertFalse([p for m, p in self.hub.tg.calls if m == "sendMessage"])
        self.assertTrue([p for m, p in self.hub.tg.calls if m == "editMessageText" and "גשר" in p["text"]])

    def test_all_titles_mode_streams_under_genre_headers(self):
        gc = self.hub.genre_channel
        mid, _ = add_title(self.db, "אקשן אחד")
        self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,28)", (mid,))
        gc.add(-7007, "ערוץ")
        self.hub.vault_posts.set_mirror_genres(-7007, [28])
        self.db.x("UPDATE genre_mirrors SET mode='all' WHERE chat_id=-7007")
        t = self.hub.vault_posts.target("m-7007")
        self.assertEqual(t["layout"], "stream")
        run(self.hub.vault_posts.place_title("m-7007", mid))
        msgs = [p.get("text", "") for m, p in self.hub.tg.calls if m == "sendMessage" and p["chat_id"] == -7007]
        self.assertTrue(msgs and "אקשן" in msgs[0])                          # the genre's header first


class ForumGenreTopicTests(Fast, unittest.TestCase):
    def test_forum_group_gets_a_topic_per_genre(self):
        hub, _tm = adult_hub(vault=True)
        db = hub.db
        orig = hub.tg.call

        async def call(method, **p):
            if method == "createForumTopic":
                hub.tg.calls.append((method, p))
                return {"message_thread_id": 4242}
            return await orig(method, **p)
        hub.tg.call = call
        db.x("INSERT INTO genre_mirrors(chat_id,title,genres,forum,topics,added) VALUES(-8008,'פורום','[28, 35]',1,'{\"by\": \"genre\"}',1)")
        mid, _ = add_title(db, "קומדיה")
        db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,35)", (mid,))
        run(hub.vault_posts.place_title("m-8008", mid))
        made = [p for m, p in hub.tg.calls if m == "createForumTopic"]
        self.assertEqual([p["name"] for p in made], [f"🎭 {G.name(35)}"])
        photo = [p for m, p in hub.tg.calls if m == "sendPhoto" and p["chat_id"] == -8008][-1]
        self.assertEqual(photo["message_thread_id"], 4242)
        mid2, _ = add_title(db, "עוד קומדיה")
        db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,35)", (mid2,))
        run(hub.vault_posts.place_title("m-8008", mid2))
        self.assertEqual(len([p for m, p in hub.tg.calls if m == "createForumTopic"]), 1)     # made once


# ================================================================================================ ו: the scan banner
class ScanSelectTests(unittest.TestCase):
    def test_full_scan_resets_marks_and_runs_as_a_job(self):
        hub = make_hub()
        from app.tguser import store as tgstore
        for cid in (-1, -2, -3):
            tgstore.upsert_group(hub.db, cid, f"g{cid}")
            hub.db.meta_set(f"media_scan:{cid}:pv", "500")
        hub.adult.set_vault(-3, "supergroup", "מחסן", {})
        ss = hub.scan_select
        self.assertEqual(ss.groups()[0]["role"], "adult_vault")             # tagged, first
        self.assertNotIn(-3, ss.chosen())                                   # not a source by default
        seen = {}

        async def run_all(**kw):
            seen.update(kw)
            return {"text": "x\n📥 ok", "short": ""}
        hub.movies.run_all = run_all

        async def go():
            job = ss.start(1, [-1, -2], full=True)
            await job.task
            return job
        job = run(go())
        self.assertEqual(job.kind, "catalog")
        self.assertEqual(hub.db.meta_get("media_scan:-1:pv"), "0")
        self.assertEqual(hub.db.meta_get("media_scan:-3:pv"), "500")
        self.assertEqual(seen["groups"], [-2, -1])
        self.assertEqual(hub.db.meta_get("scansel:running"), "")


# ================================================================================================ ז: search, backup
class SearchBackupTests(unittest.TestCase):
    def test_hebrew_normalization(self):
        from app.movies import hesearch as HS
        self.assertEqual(HS.norm("שׁוֹמֵר"), HS.norm("שמר"))                  # niqqud + full / defective spelling
        self.assertEqual(HS.norm("שומר"), HS.norm("שמר"))
        self.assertEqual(HS.norm("דיג'יי"), HS.norm("דיג׳י"))
        self.assertEqual(HS.norm("מלך"), HS.norm("מלכ"))                      # final letters
        hub = make_hub()
        add_title(hub.db, "השומר הנאמן")
        add_title(hub.db, "Other")
        res = hub.movies.browse(q="השמר")
        self.assertEqual([x["title"] for x in res["items"]], ["השומר הנאמן"])
        res = hub.movies.browse(q="Oth")
        self.assertEqual([x["title"] for x in res["items"]], ["Other"])

    def test_fast_backup_still_restores(self):
        import gzip
        import shutil
        import tempfile
        from app import tgbackup
        from tests.test_v238 import file_hub
        d = tempfile.mkdtemp()
        hub = file_hub(d)
        add_title(hub.db, "לשחזור")
        gz = os.path.join(d, "b.db.gz")
        tgbackup.make_copy(hub.db.path, gz)
        with gzip.open(gz) as f:
            self.assertEqual(f.read(16), b"SQLite format 3\x00")
        raw = os.path.join(d, "restore.db")
        with gzip.open(gz) as src_, open(raw, "wb") as dst:
            shutil.copyfileobj(src_, dst)
        hub2 = file_hub(tempfile.mkdtemp())
        hub2.db.restore_from(raw)                                          # /restore: the bot's library and keys come back
        self.assertEqual(hub2.db.one("SELECT COUNT(*) c FROM files")["c"], 1)
        hub2.db.restore_from(gz)                                           # straight from the .gz too
        self.assertEqual(hub2.db.one("SELECT COUNT(*) c FROM files")["c"], 1)

    def test_backup_skipped_when_nothing_changed(self):
        import tempfile
        from tests.test_v238 import file_hub
        d = tempfile.mkdtemp()
        hub = file_hub(d)
        tb = hub.tgbackup
        s1 = tb.signature()
        self.assertEqual(s1, tb.signature())
        add_title(hub.db, "חדש")
        self.assertNotEqual(s1, tb.signature())


if __name__ == "__main__":
    unittest.main()
