"""Wave 6 part C (2.15.0): search and discovery."""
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
from app.movies.search_x import loose, norm, skeleton  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = ["search_autocomplete", "search_by_actor", "search_by_plot", "he_fuzzy_search", "translit_search", "partial_word_search",
        "combo_filters", "filter_chips", "saved_search", "search_alert", "global_search_bar", "image_search_poster", "hum_search",
        "grouped_results", "did_you_mean", "search_ranking", "search_in_my_list", "search_history_clear", "my_list", "results_count"]


def movie(db, title, title_en="", overview="", type_="movie", sends=0, rating=7.0, flags=""):
    return db.x("INSERT INTO movies(key,type,title,title_en,orig_title,year,rating,n_sources,added,overview,send_count,flags) "
                "VALUES(?,?,?,?,?,?,?,1,?,?,?,?)", (f"{type_}:{title}", type_, title, title_en, title_en, 2020, rating, time.time(),
                                                   overview, sends, flags))


class SearchTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.db = self.hub.db
        self.mv = self.hub.movies
        self.ids = {
            "batman": movie(self.db, "באטמן", "Batman", "גיבור על מגן על העיר גות'האם", sends=50),
            "avengers": movie(self.db, "הנוקמים", "Avengers", "גיבורי על מתאחדים נגד אויב", sends=10),
            "robot": movie(self.db, "וול-אי", "WALL-E", "רובוט קטן שמתאהב ברובוטית ומציל את כדור הארץ"),
            "series": movie(self.db, "פאודה", "Fauda", "סדרת מתח", type_="series", flags="sub"),
            "dub": movie(self.db, "פרוזן", "Frozen", "שתי אחיות וממלכה קפואה", flags="dub"),
        }
        self.db.x("INSERT INTO movie_people(movie_id,person_id,name,role,ord) VALUES(?,?,?,?,0)", (self.ids["batman"], 77, "כריסטיאן בייל", "cast"))

    def on(self, *k):
        self.hub.core.reg.set_many(list(k), "on", 1, with_deps=True)

    def ids_of(self, q, **kw):
        return [c["id"] for c in self.mv.browse(q=q, **kw)["items"]]

    def test_normalizing(self):
        self.assertEqual(norm("הַתִּקְוָה"), "התקוה")
        self.assertEqual(norm("ג'וקר"), norm("גוקר"))
        self.assertEqual(norm("דוויד"), norm("דויד"))
        self.assertEqual(loose("באטמן"), ["בטמנ"])
        self.assertEqual(skeleton("אוונג'רס"), skeleton("Avengers"))
        self.assertEqual(skeleton("הארי פוטר"), skeleton("Harry Potter"))

    def test_nothing_extra_while_off(self):
        self.assertEqual(self.ids_of("בטמ"), [])
        self.assertEqual(self.ids_of("אוונג'רס"), [])

    def test_partial_fuzzy_translit_actor_plot(self):
        self.on("partial_word_search", "he_fuzzy_search", "translit_search", "search_by_actor", "search_by_plot")
        self.assertEqual(self.ids_of("בטמ"), [self.ids["batman"]])                  # partial, without the vowel letter
        self.assertEqual(self.ids_of("אוונג'רס"), [self.ids["avengers"]])          # transliteration
        self.assertEqual(self.ids_of("הנוקמם"), [self.ids["avengers"]])            # one letter wrong
        self.assertIn(self.ids["batman"], self.ids_of("כריסטיאן בייל"))           # an actor
        self.assertEqual(self.ids_of("רובוט שמתאהב ומציל"), [self.ids["robot"]])   # the plot
        self.assertEqual(self.ids_of("בטמ", type_="series"), [])                    # filters still apply

    def test_ranking_exact_first(self):
        movie(self.db, "באטמן חוזר", "Batman Returns", sends=500)
        self.on("search_ranking")
        self.assertEqual(self.ids_of("באטמן")[0], self.ids["batman"])

    def test_did_you_mean_suggest_people(self):
        self.on("did_you_mean", "search_autocomplete", "search_by_actor")
        sx = self.mv.searchx
        self.assertEqual(sx.did_you_mean("באטמנ"), "")                          # (the same after normalizing)
        self.assertEqual(sx.did_you_mean("פרוזנן"), "פרוזן")
        self.assertEqual([x["id"] for x in sx.suggest("הנו")], [self.ids["avengers"]])
        self.assertEqual(sx.people("בייל")[0]["id"], 77)

    def test_saved_and_alerts(self):
        sx = self.mv.searchx
        with self.assertRaises(ValueError):
            sx.save(5, "x", {})
        self.on("saved_search", "search_alert")
        sid = sx.save(5, "באטמן", {"min_rating": 7, "junk": 1}, "")
        self.assertEqual(sx.saved(5)[0]["filters"], {"min_rating": 7})
        sx.unsave(5, sid)
        self.assertEqual(sx.saved(5), [])
        sx.alert(5, "מטריקס")
        self.assertEqual(sx.alerts_after_build(), [])
        movie(self.db, "מטריקס", "The Matrix")
        out = sx.alerts_after_build()
        self.assertEqual(out[0][0], 5)
        self.assertEqual(sx.alerts_after_build(), [])                             # once

    def test_grouped_and_filters(self):
        self.on("grouped_results", "combo_filters", "search_in_my_list", "my_list")
        self.hub.music._insert({"title": "באטמן שיר", "artist": "להקה"})
        g = self.mv.searchx.grouped("באטמן")
        self.assertEqual([c["id"] for c in g["movies"]], [self.ids["batman"]])
        self.assertEqual(g["songs"][0]["title"], "באטמן שיר")
        from app.movies.search_x import extra_where
        w = extra_where(5, "dub")
        self.assertEqual([c["id"] for c in self.mv.browse(extra=w)["items"]], [self.ids["dub"]])
        self.mv.personal.mark(5, self.ids["series"], "list", True)
        w = extra_where(5, mylist=True)
        self.assertEqual([c["id"] for c in self.mv.browse(extra=w)["items"]], [self.ids["series"]])

    # ------------------------------------------------------------ HTTP
    def req(self, method, url, body=None):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        if not hasattr(self, "app"):
            self.app = create_app(self.hub.s)
            self.app.state.hub = self.hub
        return call(self.app, method, url, user={"id": 5, "is_admin": False}, body=body)

    def test_http(self):
        self.on(*KEYS)
        st, r = self.req("GET", "/api/movies/browse?q=" + "פרוזנן")
        self.assertEqual((st, [c["id"] for c in r["items"]]), (200, [self.ids["dub"]]))     # fuzzy found it
        self.hub.core.reg.set_many(["he_fuzzy_search", "partial_word_search", "translit_search"], "off", 1, force=True)
        st, r = self.req("GET", "/api/movies/browse?q=" + "פרוזנן")
        self.assertEqual((r["items"], r["did_you_mean"], r["can_alert"]), ([], "פרוזן", True))
        st, r = self.req("GET", "/api/movies/browse?q=" + "בייל")
        self.assertEqual(r["people"][0]["id"], 77)
        st, r = self.req("GET", "/api/movies/browse?person=77")
        self.assertEqual([c["id"] for c in r["items"]], [self.ids["batman"]])
        st, r = self.req("GET", "/api/movies/suggest?q=" + "פא")
        self.assertEqual(r["items"][0]["id"], self.ids["series"])
        st, r = self.req("GET", "/api/search/all?q=" + "באטמן")
        self.assertEqual(st, 200)
        self.assertEqual(self.req("POST", "/api/movies/saved-searches", {"q": "x"})[0], 200)
        self.assertEqual(self.req("POST", "/api/movies/search-alert", {"q": "שום דבר"})[0], 200)
        self.assertEqual(self.req("DELETE", "/api/search/history")[0], 200)
        self.assertEqual(self.req("POST", "/api/movies/search-image", {"image": "data:image/jpeg;base64,AAAA"})[0], 404)   # no vision model
        self.hub.core.reg.set_state("search_autocomplete", "off", 1, force=True)
        self.assertEqual(self.req("GET", "/api/movies/suggest?q=x")[0], 404)

    def test_bot_did_you_mean_and_alert(self):
        self.on("did_you_mean", "search_alert")
        from app.bot import Bot
        bot = Bot(self.hub)
        asyncio.run(bot.movies_search(5, 5, "פרוזנן"))
        txt = " ".join(str(x) for x in self.hub.tg.sent + self.hub.tg.calls)
        self.assertIn("התכוונת ל", txt)
        self.assertIn("mvl:q:פרוזן", txt)
        self.assertTrue(self.db.one("SELECT 1 FROM search_alerts WHERE user_id=5"))


if __name__ == "__main__":
    unittest.main()
