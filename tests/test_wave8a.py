"""Wave 8 part A (2.20.0): AI and smarts."""
import asyncio
import json
import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.ai_x import AILimit, jparse  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave8a_keys.txt"), encoding="utf-8").read().split()


def run(c):
    return asyncio.run(c)


def movie(db, title, type_="movie", year=2020, overview="", rating=7.0, genres=()):
    mid = db.x("INSERT INTO movies(key,type,title,year,rating,n_sources,added,overview) VALUES(?,?,?,?,?,1,?,?)",
               (f"{type_}:{title}", type_, title, year, rating, time.time(), overview))
    for g in genres:
        db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,?)", (mid, g))
    return mid


class FakeRouter:
    """Stands in for router.chat: answers with the next text in the queue, and remembers what it got."""

    def __init__(self, real, answers):
        self.real, self.answers, self.calls = real, list(answers), []

    async def chat(self, messages, system="", **kw):
        self.calls.append({"messages": messages, "system": system, **kw})
        text = self.answers.pop(0) if self.answers else "בסדר"
        return SimpleNamespace(text=text, provider="groq", model="m", ms=5, tokens_in=10, tokens_out=10, cost=0.0, fallback=False,
                               attempts=kw.get("_attempts", []))


class AITests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.ax = self.hub.aix
        self.db = self.hub.db
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)
        self.hub.community.seen(5, {"first_name": "דנה"})

    def fake(self, *answers):
        fr = FakeRouter(self.hub.router, answers)
        self.hub.router.chat = fr.chat
        return fr

    def test_all_live(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)

    def test_jparse(self):
        self.assertEqual(jparse('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(jparse("כן [1, 2]"), [1, 2])
        self.assertIsNone(jparse("שום דבר"))

    def test_catalog_aware_and_ground_check(self):
        h = movie(self.db, "הצעקה", genres=(27,))
        movie(self.db, "קומדיה", genres=(35,))
        fr = self.fake(f"כדאי לראות:\n• הצעקה - מפחיד\n• סרט שלא קיים\n[[movies: {h}, 99999]]")
        out = run(self.hub.chat(5, "תמליץ לי על סרט אימה"))
        self.assertIn("הצעקה", fr.calls[0]["system"])
        self.assertNotIn("קומדיה", fr.calls[0]["system"])                 # only the genre asked for
        self.assertEqual([c["id"] for c in out["movies"]], [h])             # the unknown id is dropped
        self.assertNotIn("סרט שלא קיים", out["reply"])                       # ai_ground_check
        self.assertIn("הצעקה", out["reply"])

    def test_persona_context_safe_translate(self):
        self.ax.set_prefs(5, persona="short", ctx=3, safe=True)
        with self.assertRaises(ValueError):
            self.ax.set_prefs(5, persona="pirate")
        self.assertEqual(self.ax.context_len(5), 3)
        for i in range(5):
            self.hub._remember(5, "user", f"שאלה {i}")
        self.assertEqual(len(self.hub.history(5)), 3)
        fr = self.fake("זה shit גדול")
        out = run(self.hub.chat(5, "תרגם hello"))
        sysmsg = fr.calls[0]["system"]
        self.assertIn("briefly", sysmsg)
        self.assertIn("Safe mode", sysmsg)
        self.assertIn("translate", sysmsg)
        self.assertNotIn("shit", out["reply"])

    def test_daily_limit(self):
        self.hub.features.set_cfg("ai_rate_limit_user", per_day=2)
        self.fake("א", "ב", "ג")
        run(self.hub.chat(5, "1"))
        run(self.hub.chat(5, "2"))
        with self.assertRaises(AILimit):
            run(self.hub.chat(5, "3"))
        run(self.hub.chat(1, "admin has no limit"))
        self.assertEqual(self.ax.prefs(5)["left_today"], 0)

    def test_role_and_task_models(self):
        pid = self.hub.router.add_from_preset("groq", "gsk_key_aaaa1")
        self.ax.set_role_model("user", pid, "llama-x")
        self.assertEqual(self.ax.role_model(5), (pid, "llama-x"))
        self.assertIsNone(self.ax.role_model(1))
        self.ax.set_task_model("simple", pid, "small")
        self.assertEqual(self.ax.task_model("simple"), (pid, "small"))
        self.assertIsNone(self.ax.task_model("complex"))
        with self.assertRaises(ValueError):
            self.ax.set_task_model("nope", pid)

    def test_fallback_notice(self):
        sent = []

        async def notify(text, buttons=None):
            sent.append(text)
        self.hub.notify_admins = notify
        res = SimpleNamespace(provider="cerebras", model="m2", attempts=[{"provider": "groq", "key": "k1", "status": 429, "error": "rate"}])

        async def go():
            self.ax.on_result(res)
            self.ax.on_result(res)                                            # once an hour
            await asyncio.sleep(0.05)
        run(go())
        self.assertEqual(len(sent), 1)
        self.assertIn("groq", sent[0])

    def test_prompts_export_tip_optin(self):
        pid = self.ax.save_prompt(5, "סיכום", "סכם לי את זה")
        self.assertEqual(self.ax.prompts(5)[0]["name"], "סיכום")
        self.ax.del_prompt(5, pid)
        self.assertEqual(self.ax.prompts(5), [])
        self.db.x("INSERT INTO chat_log(user_id,role,content,ts) VALUES(5,'user','שלום',?)", (time.time(),))
        self.assertIn("שלום", self.ax.export(5))
        self.assertTrue(self.ax.tip())
        self.assertTrue(self.ax.optin(5, "weekly_digest", True))
        self.assertFalse(self.ax.optin(5, "weekly_digest", False))

    def test_help_bot_context(self):
        self.ax._docs = [("F.md", "## פלייליסטים\nבנגן אפשר ליצור פלייליסט וללחוץ על הוספה."), ("F.md", "## אחר\nמשהו אחר לגמרי בלי קשר.")]
        fr = self.fake("תשובה")
        run(self.hub.chat(5, "איך יוצרים פלייליסט בבוט?"))
        self.assertIn("ליצור פלייליסט", fr.calls[0]["system"])

    def test_intent_next_episode(self):
        sid = movie(self.db, "שובר שורות", "series")
        ids = [self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,season,episode) VALUES(?,?,?,1,?,1,?)", (sid, f"e{e}", "lib", e, e))
               for e in (1, 2, 3)]
        self.db.x("INSERT INTO sent_log(user_id,movie_id,source_id,season,episode,ts) VALUES(5,?,?,1,1,?)", (sid, ids[0], time.time()))
        it = run(self.ax.intent(5, "תן לי את הפרק הבא של שובר שורות"))
        self.assertEqual((it["kind"], it["episode"], it["source_id"]), ("episode", 2, ids[1]))
        self.assertEqual(run(self.ax.intent(5, "תשמיע לי את בוהמיאן ראפסודי")), {"kind": "song", "q": "בוהמיאן ראפסודי"})
        self.assertIsNone(run(self.ax.intent(5, "מה שלומך")))

    def test_recs(self):
        a = movie(self.db, "אקשן 1", genres=(28,))
        b = movie(self.db, "אקשן 2", genres=(28,), rating=9)
        movie(self.db, "דרמה", genres=(18,))
        self.db.x("INSERT INTO sent_log(user_id,movie_id,source_id,season,episode,ts) VALUES(5,?,0,0,0,?)", (a, time.time()))
        self.assertEqual([c["id"] for c in self.ax.recs(5)], [b])

    def test_title_texts_cached(self):
        mid = movie(self.db, "סרט", overview="A man goes on a trip.")
        fr = self.fake("סיכום קצר", "אדם יוצא למסע.", "משפט מושך")
        self.assertEqual(run(self.ax.title_text(mid, "summary")), "סיכום קצר")
        self.assertEqual(run(self.ax.title_text(mid, "summary")), "סיכום קצר")             # from the cache
        self.assertEqual(len(fr.calls), 1)
        self.assertEqual(run(self.ax.title_text(mid, "overview_he")), "אדם יוצא למסע.")
        self.assertEqual(self.db.one("SELECT overview_he FROM movies WHERE id=?", (mid,))["overview_he"], "אדם יוצא למסע.")
        run(self.ax.title_text(mid, "short"))
        ex = self.ax.item_extras({"id": mid, "overview": "x"})
        self.assertEqual(ex["tagline_ai"], "משפט מושך")
        with self.assertRaises(ValueError):
            run(self.ax.title_text(mid, "glossary"))                          # series only
        self.hub.core.reg.set_many(["ai_quick_review"], "off", 1)
        with self.assertRaises(ValueError):
            run(self.ax.title_text(mid, "review"))

    def test_compare_and_chat_search(self):
        a = movie(self.db, "מסכה", genres=(35,), year=1994)
        b = movie(self.db, "דרמה כבדה", genres=(18,))
        self.fake("• אחד מצחיק\n• אחד כבד", json.dumps({"genres": ["comedy"], "type": "movie", "year_from": 1990}))
        self.assertIn("מצחיק", run(self.ax.compare(a, b)))
        with self.assertRaises(ValueError):
            run(self.ax.compare(a, a))
        r = run(self.ax.chat_search(5, "משהו מצחיק משנות ה-90"))
        self.assertEqual([c["id"] for c in r["items"]], [a])

    def test_search_fallback(self):
        mid = movie(self.db, "Inception", year=2010)
        fr = self.fake('["Inception", "Interstellar"]')
        r = run(self.ax.search_fallback("insepshon"))
        self.assertEqual([c["id"] for c in r["items"]], [mid])
        run(self.ax.search_fallback("insepshon"))                              # cached
        self.assertEqual(len(fr.calls), 1)

    def test_trivia(self):
        for i in range(4):
            movie(self.db, f"כותר {i}", overview=f"עלילה {i}")
        self.fake("איזה סרט מספר על…?")
        q = run(self.ax.trivia(5))
        self.assertEqual(len(q["options"]), 4)
        right = self.db.one("SELECT answer FROM trivia WHERE id=?", (q["id"],))["answer"]
        r = self.ax.trivia_answer(5, q["id"], right)
        self.assertTrue(r["ok"])
        self.assertEqual((r["score"], r["played"]), (1, 1))

    def test_fixers_and_decide(self):
        bad = movie(self.db, "x.mkv")
        self.fake(json.dumps([{"id": bad, "name": "Extraction", "conf": 0.9}]))
        self.assertEqual(run(self.ax.fix_names()), 1)
        s = self.ax.suggestions("name")[0]
        self.ax.decide(s["id"], True, 1)
        self.assertEqual(self.db.one("SELECT title FROM movies WHERE id=?", (bad,))["title"], "Extraction")
        g = movie(self.db, "בלי ז'אנר")
        self.fake(json.dumps({str(g): ["horror", "nonsense"]}))
        self.assertEqual(run(self.ax.fix_genres()), 1)
        s = self.ax.suggestions("genre")[0]
        self.ax.decide(s["id"], True, 1)
        self.assertEqual(self.db.one("SELECT genre FROM movie_genres WHERE movie_id=?", (g,))["genre"], 27)
        k = movie(self.db, "לילדים")
        self.fake(json.dumps({str(k): 6}))
        run(self.ax.kids_classify())
        s = self.ax.suggestions("kids")
        self.ax.decide(s[0]["id"], False, 1)
        self.assertEqual(self.ax.suggestions("kids"), [])

    def test_moods_and_playlist_cover(self):
        mid = movie(self.db, "קליל")
        self.fake(json.dumps({str(mid): ["happy", "bogus"]}), "{}")
        self.assertEqual(run(self.ax.tag_moods()), 1)
        self.assertEqual([c["id"] for c in self.ax.by_mood("movie", "happy")], [mid])
        with self.assertRaises(ValueError):
            self.ax.by_mood("movie", "bogus")
        pl = self.db.x("INSERT INTO music_playlists(user_id,name,created) VALUES(5,'שלי',?)", (time.time(),))
        jpg = self.ax.playlist_cover(pl)
        self.assertEqual(jpg[:2], b"\xff\xd8")

    def test_weekly_texts(self):
        movie(self.db, "חדש השבוע")
        self.assertIn("חדש השבוע", self.ax.digest_text())
        mid = movie(self.db, "נצפה")
        self.db.x("INSERT INTO sent_log(user_id,movie_id,source_id,season,episode,minutes,ts) VALUES(5,?,0,0,0,90,?)", (mid, time.time()))
        self.fake("שבוע מעולה!")
        self.assertIn("1 כותרים", run(self.ax.user_weekly_text(5)))

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        u = {"id": 5, "is_admin": False}
        st, me = call(app, "GET", "/api/ai/me", user=u)
        self.assertEqual(st, 200)
        self.assertIn("personas", me["prefs"])
        self.assertEqual(call(app, "POST", "/api/ai/prefs", user=u, body={"persona": "formal"})[1]["persona"], "formal")
        st, r = call(app, "GET", "/api/ai/export", user=u)
        self.assertEqual(st, 200)
        mid = movie(self.db, "כותר")
        self.assertIn("ai", call(app, "GET", f"/api/ai/title/{mid}", user=u)[1])
        self.assertEqual(call(app, "GET", "/api/admin/ai", user={"id": 1, "is_admin": True})[0], 200)
        self.hub.features.set_cfg("ai_rate_limit_user", per_day=1)
        self.fake("א")
        self.assertEqual(call(app, "POST", "/api/chat", user=u, body={"message": "1"})[0], 200)
        self.assertEqual(call(app, "POST", "/api/chat", user=u, body={"message": "2"})[0], 429)


if __name__ == "__main__":
    unittest.main()
