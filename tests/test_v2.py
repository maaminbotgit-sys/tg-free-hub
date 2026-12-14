"""Version 2.0.0: the three reported bugs, the model picker and auto-updates, and the movie catalog."""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import insights  # noqa: E402
from app.ai import models as M  # noqa: E402
from app.ai.presets import PRESETS, key_problem  # noqa: E402
from app.ai.router import AIRouter, AllProvidersFailed  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import DB  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.jobs import Jobs  # noqa: E402
from app.movies import parse as P  # noqa: E402
from app.movies import MovieError  # noqa: E402
from app.tguser import store as tgstore  # noqa: E402
from app.tguser.history import GroupMessage  # noqa: E402
from tests.test_core import FakeClient, FakeTG, R  # noqa: E402

GEMINI_RETIRED = ("This model models/gemini-2.5-flash is no longer available to new users. Please update your code to use "
                  "models/gemini-3.5-flash-lite for the latest features and improvements. We recommend you to use the "
                  "Interactions API (https://aistudio.google.com/docs/get-started).")


def run(c):
    return asyncio.run(c)


def gem_ok(text="שלום"):
    return R(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


def oai_ok(text="hi"):
    return R(200, {"choices": [{"message": {"content": text}}]})


class FakeTG2(FakeTG):
    async def call(self, method, **p):
        self.calls.append((method, p))
        if method == "getMe":
            return {"username": "my_hub_bot"}
        return {"message_id": 77}


def make_hub(routes=None, **sk):
    s = Settings(bot_token="1:T", admin_ids={1}, allowed_ids={2}, secret_key="k", **sk)
    db = DB(":memory:")
    hub = Hub(s, db, FakeTG2(), AIRouter(db, "k", FakeClient(routes or []), 5))
    hub.jobs = Jobs(hub)
    return hub


def msg(uid, text, mid=5, **extra):
    return {"message": {"message_id": mid, "chat": {"id": uid, "type": "private"}, "from": {"id": uid}, "text": text, **extra}}


# ============================================================================ bug 1: Gemini retired its model
class RetiredModelTests(unittest.TestCase):
    def test_gemini_error_switches_model_by_itself_and_answers(self):
        hub = make_hub([("gemini-2.5-flash:generateContent", [R(404, {"error": {"message": GEMINI_RETIRED}})]),
                        ("v1beta/models?", [R(200, {"models": [
                            {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                            {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]}]})]),
                        ("gemini-3.5-flash-lite:generateContent", [gem_ok("עובד")])])
        r = hub.router
        pid = r.add_from_preset("gemini", "AIza_key_aaaa1")
        hub.db.x("UPDATE providers SET model='gemini-2.5-flash' WHERE id=?", (pid,))      # an old install
        res = run(r.chat([{"role": "user", "content": "היי"}]))
        self.assertEqual((res.text, res.model), ("עובד", "gemini-3.5-flash-lite"))
        self.assertEqual(hub.db.one("SELECT model FROM providers")["model"], "gemini-3.5-flash-lite")
        self.assertEqual(r.list_providers()[0]["keys"][0]["cooldown"], 0)                   # the key was not punished
        note = [t for c, t, kw in hub.tg.sent if "gemini-3.5-flash-lite" in t]
        self.assertTrue(note and "↩️" in str(hub.tg.sent[-1][2]))                           # admin told, with undo
        self.assertEqual(r.undo_model(pid), ("gemini-3.5-flash-lite", "gemini-2.5-flash"))

    def test_startup_migration_and_new_defaults(self):
        hub = make_hub()
        r = hub.router
        a = r.add_provider("gemini", "gemini", "https://generativelanguage.googleapis.com", "gemini-2.5-flash")
        b = r.add_provider("groq", "openai", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile")
        moved = r.migrate_retired()
        self.assertEqual(sorted(m[2] for m in moved), ["gemini-3.5-flash-lite", "openai/gpt-oss-120b"])
        self.assertEqual(PRESETS["gemini"]["model"], "gemini-3.5-flash-lite")
        self.assertEqual(hub.db.one("SELECT tier FROM providers WHERE id=?", (a,))["tier"], "fast")
        self.assertTrue(b)

    def test_refresh_adopts_newer_version_only_when_allowed(self):
        hub = make_hub([("v1beta/models?", [R(200, {"models": [
            {"name": f"models/{m}", "supportedGenerationMethods": ["generateContent"]}
            for m in ("gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.9-flash-preview", "gemini-3.8-flash-tts")]})])])
        r = hub.router
        pid = r.add_from_preset("gemini", "AIza_key_aaaa1")
        r.set_model(pid, "gemini-3.6-flash")
        r.set_auto_upgrade(False)
        self.assertEqual(run(r.refresh_models()), [])
        r.set_auto_upgrade(True)
        ch = run(r.refresh_models())
        self.assertEqual([c["new"] for c in ch], ["gemini-3.8-flash"])                       # stable, not preview/tts

    def test_model_id_logic(self):
        self.assertEqual(M.suggestion(GEMINI_RETIRED), "gemini-3.5-flash-lite")
        self.assertTrue(M.is_retired_error(404, GEMINI_RETIRED))
        self.assertFalse(M.is_retired_error(404, "404 page not found"))
        self.assertEqual(M.family("claude-sonnet-5-5"), M.family("claude-sonnet-6"))
        self.assertNotEqual(M.family("gemini-3.8-flash"), M.family("gemini-3.5-flash-lite"))
        self.assertEqual(M.replacement("llama-3.3-70b-versatile", ["openai/gpt-oss-120b", "whisper-large-v3"],
                                       "has been decommissioned", PRESETS["groq"]), "openai/gpt-oss-120b")

    def test_openai_quirk_learned_from_400(self):
        hub = make_hub([("api.x.ai", [R(400, {"error": {"message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens'"}},
                                        text="unsupported parameter max_tokens use max_completion_tokens"), oai_ok("ok")])])
        hub.router.add_from_preset("xai", "xai-key-aaaaaa")
        self.assertEqual(run(hub.router.chat([{"role": "user", "content": "x"}])).text, "ok")
        self.assertIn("max_completion_tokens", hub.router.client.calls[-1]["json"])


# ============================================================================ bug 2: Groq key that is not a Groq key
class KeyTests(unittest.TestCase):
    def test_grok_key_in_groq_is_explained(self):
        self.assertIn("xai", key_problem("groq", "grok-abcdef123456"))
        self.assertIn("Anthropic", key_problem("openai", "sk-ant-api03-xyz"))
        self.assertEqual(key_problem("deepseek", "sk-123456789"), "")

    def test_addkey_warns_and_dashboard_says_what_to_do(self):
        hub = make_hub([("groq", [R(401, {"error": {"message": "Invalid API Key"}})])])
        bot = Bot(hub)
        run(bot.handle(msg(1, "/addkey groq grok-not-a-groq-key-1234")))
        self.assertIn("Grok", hub.tg.sent[-1][1])
        with self.assertRaises(AllProvidersFailed):
            run(hub.router.chat([{"role": "user", "content": "x"}]))
        text = " ".join(i["text"] for i in insights.dashboard(hub)["insights"])
        self.assertIn("/addkey groq", text)
        self.assertIn("xai", text)
        run(bot.handle(msg(1, "/testai groq")))
        self.assertIn("נדחה", hub.tg.sent[-1][1])


# ============================================================================ bug 3: "3 active jobs" reported as a code bug
class JobQueueTests(unittest.TestCase):
    def test_group_scans_queue_instead_of_failing(self):
        hub = make_hub(tg_api_id=1, tg_api_hash="h", tg_user_session="S" * 60, max_active_jobs=3)
        started = []

        async def slow_sync(ref, progress=None, sleep=None):
            started.append(ref)
            await asyncio.sleep(0.05)
            return SimpleNamespace(stored=1, fetched=1, first_date="", last_date="", flood_waits=0, retries=0, seconds=0), \
                {"title": ref, "chat_id": 1, "total": 1}
        hub.tguser.sync_group = slow_sync

        async def go():
            jobs = [hub.jobs.start_sync(1, f"group{i}") for i in range(6)]          # used to fail at the 4th
            again = hub.jobs.start_sync(1, "group0")
            self.assertIs(again, jobs[0])                                              # no duplicate scan
            self.assertTrue(hub.jobs.start_catalog)
            await asyncio.gather(*(j.task for j in jobs))
            return jobs
        jobs = run(go())
        self.assertEqual([j.status for j in jobs], ["done"] * 6)
        self.assertEqual(started, [f"group{i}" for i in range(6)])                       # one at a time, in order

    def test_user_errors_are_answers_not_bug_reports(self):
        hub = make_hub()
        reported = []

        async def report(e, where, plugin=None):
            reported.append(e)
        hub.monitor.report = report
        bot = Bot(hub)
        run(bot.handle({"callback_query": {"id": "q", "from": {"id": 1}, "data": "ad:gsync:-100123",
                                           "message": {"message_id": 3, "chat": {"id": 1}}}}))
        self.assertEqual(reported, [])
        self.assertTrue(any("❌" in t for c, t, kw in hub.tg.sent))


# ============================================================================ model picker
class PickerTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub([("generativelanguage", [gem_ok("gem")]), ("anthropic.com", [
            R(200, {"content": [{"type": "text", "text": "claude"}]})]), ("groq", [oai_ok("groq")])])
        r = self.hub.router
        self.gem = r.add_from_preset("gemini", "AIza_key_aaaa1")
        self.ant = r.add_from_preset("anthropic", "sk-ant-key-111")
        self.bot = Bot(self.hub)

    def test_paid_models_only_for_admins_and_cost_uses_model_price(self):
        admin = self.hub.router.catalog(admin=True)
        user = self.hub.router.catalog(admin=False)
        self.assertTrue(any(c["model"] == "claude-opus-5-5" for c in admin))
        self.assertFalse(any(c["paid"] for c in user))
        self.hub.router.set_pref(1, self.ant, "claude-opus-5-5")
        out = run(self.hub.chat(1, "שלום"))
        self.assertEqual((out["reply"], out["model"]), ("claude", "claude-opus-5-5"))
        self.assertEqual(self.hub.router.client.calls[-1]["json"]["model"], "claude-opus-5-5")
        self.hub.router.set_pref(2, self.ant, "claude-opus-5-5")                         # a regular user
        self.assertIsNone(self.hub.model_pref(2))

    def test_auto_routing_prefers_free_and_picker_buttons(self):
        self.assertEqual(run(self.hub.chat(1, "שלום"))["reply"], "gem")                  # free Gemini before paid Claude
        run(self.bot.handle(msg(1, "/model")))
        kb = self.hub.tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
        datas = [b["callback_data"] for row in kb for b in row]
        self.assertIn("mdl:auto", datas)
        self.assertIn(f"mdl:{self.gem}:gemini-3.8-flash", datas)
        self.assertTrue(all(len(d.encode()) <= 64 for d in datas))
        run(self.bot.handle({"callback_query": {"id": "q", "from": {"id": 1}, "data": f"mdl:{self.ant}:claude-sonnet-5-5",
                                                "message": {"message_id": 9, "chat": {"id": 1}}}}))
        self.assertEqual(self.hub.router.get_pref(1), (self.ant, "claude-sonnet-5-5"))

    def test_fallback_when_picked_model_fails(self):
        self.hub.router.client.routes[1] = ("anthropic.com", [R(500, {"error": {"message": "overloaded"}})])
        self.hub.router.set_pref(1, self.ant, "claude-sonnet-5-5")
        out = run(self.hub.chat(1, "שלום"))
        self.assertEqual(out["reply"], "gem")
        self.assertTrue(out["fallback"])


# ============================================================================ movie catalog
def gm(i, text="", kind="video", name="", size=900 * 2**20, mime="video/mp4", dur=6000, ts=None):
    return GroupMessage(id=i, date="2026-01-01T00:00:00+00:00", ts=ts or 1_700_000_000 + i, sender_id=5, sender_name="x",
                        text=text, kind=kind, file_name=name, size=size, mime=mime, duration=dur)


class FakeUserClient:
    """The bits of the Telethon-backed TgUser the catalog uses."""

    def __init__(self, hub):
        self.hub, self.bridged, self.hidden = hub, [], []

    def configured(self):
        return True

    async def bridge(self, chat_id, msg_id, tag):
        self.bridged.append((chat_id, msg_id))
        # the bot receives the file a moment later, from the admin's own account
        asyncio.get_running_loop().call_later(0.01, lambda: asyncio.ensure_future(self.hub.bot.handle({"message": {
            "message_id": 500 + msg_id, "chat": {"id": 1, "type": "private"}, "from": {"id": 1},
            "caption": f"{tag}\nInception 2010", "video": {"file_id": f"F{msg_id}", "file_unique_id": f"U{msg_id}",
                                                         "file_size": 10, "mime_type": "video/mp4"}}})))
        return 999

    async def hide_own(self, mid):
        self.hidden.append(mid)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        db = self.hub.db
        tgstore.upsert_group(db, -1001, "סרטים מתורגמים")
        tgstore.upsert_group(db, -1002, "סדרות")
        tgstore.insert_batch(db, -1001, [
            gm(1, "🎬 התחלה (2010) | מתורגם\nז'אנר: מדע בדיוני, אקשן", name="Inception.2010.1080p.BluRay.x264.mkv"),
            gm(2, "Inception 2010 720p", name="Inception.2010.720p.mkv", size=700 * 2**20),
            gm(3, "טריילר", name="trailer.mp4", dur=90),                                   # too short: not a movie
            gm(4, "קובץ", kind="file", name="book.pdf", mime="application/pdf"),
            gm(5, "שרק 2 מדובב", name="Shrek.2.2004.mkv"),
        ])
        tgstore.insert_batch(db, -1002, [gm(10 + e, f"פאודה עונה 1 פרק {e}", name="") for e in (1, 2, 3)])

    def test_build_groups_files_into_titles(self):
        b = self.hub.movies.build()
        self.assertEqual(b["titles"], 3)
        st = self.hub.movies.stats()
        self.assertEqual((st["movies"], st["series"]), (2, 1))
        inc = [x for x in self.hub.movies.browse(q="inception")["items"]]
        self.assertEqual(len(inc), 1)
        it = self.hub.movies.item(inc[0]["id"])
        self.assertEqual(it["title"], "התחלה")
        self.assertEqual([s["quality"] for s in it["sources"]], ["1080p", "720p"])
        self.assertEqual(set(it["genres"]), {"מדע בדיוני", "אקשן"})
        fauda = self.hub.movies.browse(q="פאודה")["items"][0]
        self.assertEqual(fauda["type"], "series")
        self.assertEqual(len(self.hub.movies.item(fauda["id"])["sources"]), 3)
        self.assertEqual(self.hub.movies.build()["new_titles"], 0)                        # incremental: nothing new
        shrek = self.hub.movies.browse(genre=90002)["items"]
        self.assertEqual([x["title"] for x in shrek], ["שרק 2"])

    def test_home_rows_banners_and_groups(self):
        self.hub.movies.build()
        h = self.hub.movies.home()
        self.assertTrue(h["hero"])
        self.assertEqual(h["rows"][0]["id"], "recent")
        self.assertEqual({g["title"] for g in h["groups"]}, {"סרטים מתורגמים", "סדרות"})
        self.assertEqual(self.hub.movies.browse(group="-1002")["items"][0]["type"], "series")

    def test_send_from_group_goes_through_the_bridge_once(self):
        self.hub.movies.build()
        self.hub.tguser = FakeUserClient(self.hub)
        self.hub.bot = Bot(self.hub)
        mid = self.hub.movies.browse(q="inception")["items"][0]["id"]
        src = self.hub.movies.item(mid)["sources"][0]

        async def go():
            await self.hub.movies.send(src["id"], 2)
            await asyncio.sleep(0.02)
            await self.hub.movies.send(src["id"], 2)                                         # second time: from the bot
        run(go())
        self.assertEqual(len(self.hub.tguser.bridged), 1)
        copies = [p for m, p in self.hub.tg.calls if m == "copyMessage"]
        self.assertEqual(len(copies), 2)
        self.assertEqual((copies[0]["chat_id"], copies[0]["from_chat_id"]), (2, 1))
        self.assertTrue(self.hub.movies.item(mid)["sources"][0]["ready"])
        self.assertEqual(self.hub.tguser.hidden, [999])
        self.assertEqual(self.hub.movies.build()["new_titles"], 0)                           # bridge copy is not a new title

    def test_send_without_account_is_a_clear_error(self):
        self.hub.movies.build()
        mid = self.hub.movies.browse(q="inception")["items"][0]["id"]
        with self.assertRaises(MovieError) as cm:
            run(self.hub.movies.send(self.hub.movies.item(mid)["sources"][0]["id"], 2))
        self.assertIn("/login", str(cm.exception))

    def test_bot_movies_commands(self):
        self.hub.movies.build()
        bot = Bot(self.hub)
        run(bot.handle(msg(2, "/movies פאודה")))
        kb = self.hub.tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
        self.assertTrue(kb[0][0]["callback_data"].startswith("mv:"))
        run(bot.handle({"callback_query": {"id": "q", "from": {"id": 2}, "data": kb[0][0]["callback_data"],
                                           "message": {"message_id": 3, "chat": {"id": 2}}}}))
        self.assertIn("פאודה", self.hub.tg.sent[-1][1])

    def test_tmdb_enrichment_merges_duplicates(self):
        hub = make_hub([("search/movie", [R(200, {"results": [{"id": 27205, "title": "התחלה", "original_title": "Inception",
                                                               "release_date": "2010-07-15", "overview": "גנב שגונב סודות",
                                                               "poster_path": "/p.jpg", "backdrop_path": "/b.jpg",
                                                               "vote_average": 8.4, "vote_count": 30000,
                                                               "genre_ids": [28, 878], "popularity": 90}]})]),
                        ("search/tv", [R(200, {"results": []})])])
        db = hub.db
        tgstore.upsert_group(db, -1001, "א")
        tgstore.insert_batch(db, -1001, [gm(1, "התחלה (2010)", name=""), gm(2, "", name="Inception.2010.mkv")])
        hub.movies.build()
        self.assertEqual(hub.movies.stats()["titles"], 2)                                   # Hebrew-only + English-only
        hub.movies.set_tmdb_key("0123456789abcdef0123456789abcdef")
        res = run(hub.movies.enrich())
        self.assertEqual((res["found"], res["merged"]), (2, 1))
        items = hub.movies.browse()["items"]
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["poster"].endswith("/w342/p.jpg"))
        self.assertEqual(hub.movies.item(items[0]["id"])["rating"], 8.4)
        self.assertEqual(len(hub.movies.item(items[0]["id"])["sources"]), 2)

    def test_parser(self):
        p = P.parse("Breaking.Bad.S02E05.720p.WEB-DL.mkv")
        self.assertEqual((p["title"], p["type"], p["season"], p["episode"], p["quality"]), ("Breaking Bad", "series", 2, 5, "720p"))
        p = P.parse("", "🎬 הנוקם האפל (2008) | מתורגם")
        self.assertEqual((p["title"], p["year"]), ("הנוקם האפל", 2008))
        self.assertEqual(P.parse("1917.2019.1080p.mkv")["title"], "1917")
        self.assertIsNone(P.parse("", "להצטרפות לערוץ https://t.me/x"))


if __name__ == "__main__":
    unittest.main()
