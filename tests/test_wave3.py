"""Wave 3 (2.9.0): the server and bot side of the small things (the web side is checked in a browser)."""
import asyncio
import os
import sys
import time
import unittest
from datetime import datetime, timezone

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import wave3  # noqa: E402
from app.registry import Viewer  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

W3_BOT = ["bot_aliases", "surprise_me", "bot_dnd", "quick_feedback_btn", "last_chat_memory", "hide_keyboard",
          "shabbat_mode", "status_chip", "relative_time", "copy_link_btn"]


def add_movie(db, title, tmdb=0, kind="movie"):
    mid = db.x("INSERT INTO movies(key,type,title,tmdb_id,n_sources,added) VALUES(?,?,?,?,1,?)",
               (f"{kind}:{title}", kind, title, tmdb, time.time()))
    db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id) VALUES(?,?,?,?,?)", (mid, f"f:{mid}", "lib", 1, mid))
    return mid


class Wave3ServerTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.db = self.hub.db

    def test_shabbat_window(self):
        # 2026-12-18 is a Friday: Shabbat starts around 16:00 Israel time (14:00 UTC) and ends Saturday ~17:20 Israel
        self.assertFalse(wave3.is_shabbat(datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)))
        self.assertTrue(wave3.is_shabbat(datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc)))
        self.assertTrue(wave3.is_shabbat(datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)))
        self.assertFalse(wave3.is_shabbat(datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)))
        s, e = wave3.shabbat_window(datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc))
        self.assertTrue(13 <= s.hour <= 14, s)                        # ~16:00 Israel (UTC+2)

    def test_surprise_skips_what_was_received(self):
        a, b = add_movie(self.db, "א"), add_movie(self.db, "ב")
        wave3.record_seen(self.db, 5, a)
        for _ in range(10):
            self.assertEqual(wave3.surprise(self.db, 5)["id"], b)
        wave3.record_seen(self.db, 5, b)
        self.assertIsNone(wave3.surprise(self.db, 5))

    def test_resolve_tmdb_link(self):
        mid = add_movie(self.db, "הנוקמים", 24428)
        sid = add_movie(self.db, "שובר שורות", 1396, "series")
        self.assertEqual(asyncio.run(wave3.resolve_link(self.hub, "https://www.themoviedb.org/movie/24428-the-avengers")), mid)
        self.assertEqual(asyncio.run(wave3.resolve_link(self.hub, "https://www.themoviedb.org/tv/1396")), sid)
        self.assertEqual(asyncio.run(wave3.resolve_link(self.hub, "https://example.com/x")), 0)

    def test_extras_and_etag(self):
        c = self.hub.core
        v = Viewer("app", 5)
        base = c.ui_manifest(v)["extras"]                   # 2.30.0: wave 9 ideas add their own extras by default
        self.assertNotIn("catalog_updating", base)
        c.reg.set_state("status_chip", "on", 1)
        after = {k: x for k, x in c.ui_manifest(v)["extras"].items() if k != "_fr"}   # _fr lists recently changed keys
        self.assertEqual(after, {**{k: x for k, x in base.items() if k != "_fr"}, "catalog_updating": False})

    def test_browse_total(self):
        for t in ("אבג", "אבד", "זזז"):
            add_movie(self.db, t)
        out = self.hub.movies.browse(total=True)
        self.assertEqual(out["total"], 3)

    def test_ago(self):
        self.hub.core.reg.set_state("relative_time", "on", 1)
        now = time.time()
        self.assertEqual(wave3.ago_he(now - 10, now), "עכשיו")
        self.assertEqual(wave3.ago_he(now - 7200, now), "לפני שעתיים")
        self.assertEqual(wave3.ago_he(now - 3 * 86400, now), "לפני 3 ימים")


class Wave3BotTests(unittest.TestCase):
    def setUp(self):
        from app.bot import Bot
        self.hub = make_hub()
        self.bot = Bot(self.hub)
        self.hub.core.reg.set_many(W3_BOT, "on", 1, with_deps=True)

    def texts(self):
        out = [t for _c, t, _k in self.hub.tg.sent]
        out += [c[1].get("text", "") or c[1].get("caption", "") for c in self.hub.tg.calls if c[0] in ("sendMessage", "editMessageText", "sendPhoto")]
        return "\n".join(out)

    def say(self, uid, text):
        asyncio.run(self.bot.on_message({"chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "x"},
                                         "text": text, "message_id": 1}))
        return self.texts()

    def test_alias_and_surprise_and_deep_link(self):
        mid = add_movie(self.hub.db, "סרט מפתיע")
        self.assertIn("סרט מפתיע", self.say(2, "/r"))
        self.hub.tg.sent.clear(); self.hub.tg.calls.clear()
        self.assertIn("סרט מפתיע", self.say(2, f"/start mv_{mid}"))

    def test_dnd_and_feedback(self):
        self.say(2, "/dnd 2")
        self.assertTrue(wave3.muted(self.hub.db, 2))
        self.say(2, "/dnd off")
        self.assertFalse(wave3.muted(self.hub.db, 2))
        self.say(2, "/feedback הכל מעולה")
        self.assertIn("משוב ממשתמש 2", self.texts())

    def test_last_action_offered_on_home(self):
        self.say(2, "/search מטריקס")
        self.assertEqual(wave3.last(self.hub.db, 2), "/search מטריקס")
        self.hub.tg.calls.clear(); self.hub.tg.sent.clear()
        self.say(2, "/start")
        kb = str([c for c in self.hub.tg.calls] + self.hub.tg.sent)
        self.assertIn("להמשיך", kb)

    def test_aliases_off_means_unknown(self):
        self.hub.core.reg.set_state("bot_aliases", "off", 1)
        self.hub.tg.sent.clear()
        self.assertNotIn("אין עוד מה להציע", self.say(2, "/r"))


if __name__ == "__main__":
    unittest.main()
