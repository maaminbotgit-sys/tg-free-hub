"""Feature switches (2.6.0): the catalog of ideas, on / off / cancel, settings, and the built features."""
import asyncio
import os
import sys
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import features  # noqa: E402
from app.credits import CREDITS, credits_line, credits_text  # noqa: E402
from app.jobs import JobError  # noqa: E402
from app.movies import parse as mparse  # noqa: E402
from tests.test_features import make_hub  # noqa: E402


class CatalogTests(unittest.TestCase):
    def test_catalog_is_big_and_consistent(self):
        self.assertGreaterEqual(len(features.CATALOG), 300)
        for f in features.CATALOG.values():
            self.assertIn(f.cat, features.CATS)
            self.assertTrue(f.name and f.desc and f.how, f.id)
            self.assertRegex(f.id, r"^[a-z0-9_]{3,28}$")          # fits a Telegram callback (ad:fs:<id>:cancelled < 64 bytes)
            self.assertLess(len(f"ad:fs:{f.id}:cancelled".encode()), 64)
        for fid in features.LIVE | features.FIXED | features.DEFAULT_ON | set(features.CFG_DEFAULTS):
            self.assertIn(fid, features.CATALOG, fid)

    def test_credits(self):
        self.assertEqual([n for n, _ in CREDITS], ["מר ✖️✖️✖️✖️", "Yy15Aa26"])
        self.assertIn("Yy15Aa26", credits_line())
        self.assertIn("מר ✖️✖️✖️✖️", credits_text("2.6.0"))


class FlagTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.fl = self.hub.features

    def test_defaults_and_states(self):
        self.assertEqual(self.fl.state("title_clean_extra"), "on")          # safe fixes start on
        self.assertEqual(self.fl.state("maintenance_mode"), "off")          # behaviour changes start off
        self.assertEqual(self.fl.state("kids_mode"), "off")                 # a planned idea has a switch too
        self.fl.set_state("kids_mode", "on")
        self.assertTrue(self.fl.on("kids_mode"))
        self.fl.set_state("kids_mode", "cancelled")
        self.assertFalse(self.fl.on("kids_mode"))
        self.assertEqual(self.fl.state("kids_mode"), "cancelled")
        self.fl.reset("kids_mode")
        self.assertEqual(self.fl.state("kids_mode"), "off")
        with self.assertRaises(ValueError):
            self.fl.set_state("kids_mode", "maybe")
        with self.assertRaises(KeyError):
            self.fl.set_state("no_such_idea", "on")
        self.assertFalse(self.fl.on("no_such_idea"))

    def test_survives_restart_and_marks_backup(self):
        self.hub.db.dirty = False
        self.fl.set_state("kids_mode", "on")
        self.assertTrue(self.hub.db.dirty)                                  # the next auto-backup includes the switch
        again = features.Flags(self.hub.db)                                  # a fresh object reads the saved value
        self.assertEqual(again.state("kids_mode"), "on")

    def test_settings_are_validated(self):
        self.assertEqual(self.fl.cfg("daily_dl_limit", "limit"), 5)
        self.fl.set_cfg("daily_dl_limit", limit="3")
        self.assertEqual(self.fl.cfg("daily_dl_limit", "limit"), 3)
        with self.assertRaises(ValueError):
            self.fl.set_cfg("daily_dl_limit", limit="abc")
        with self.assertRaises(ValueError):
            self.fl.set_cfg("daily_dl_limit", limit="-1")
        with self.assertRaises(ValueError):
            self.fl.set_cfg("daily_dl_limit", nope="1")

    def test_view_and_counts(self):
        v = self.fl.view("catalog")
        self.assertTrue(v and all(i["cat"] == "catalog" for i in v))
        c = self.fl.counts()
        self.assertEqual(sum(c.values()), len(features.CATALOG))
        self.assertEqual(set(self.fl.public()), features.LIVE)


class BuiltFeatureTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.fl = self.hub.features

    def test_title_cleaning(self):
        p = mparse.parse("צפייה מהנה סרט הנוקמים 2012.mkv")
        self.assertEqual(p["title"], "הנוקמים")
        self.assertEqual(mparse.parse("BreakingBad.S01E01.720p.mkv")["title"], "Breaking Bad")
        self.fl.set_state("title_clean_extra", "off")
        self.assertIn("צפייה מהנה", mparse.parse("צפייה מהנה סרט הנוקמים 2012.mkv")["title"])
        self.assertEqual(mparse.parse("1917.2019.1080p.mkv")["title"], "1917")     # numbers that are names survive

    def test_dual_names(self):
        p = mparse.parse("Avengers \\ הנוקמים (2012).mkv")
        self.assertEqual((p["title_he"], p["title_en"], p["year"]), ("הנוקמים", "Avengers", 2012))
        p = mparse.parse("Fast / מהיר ועצבני.mkv")
        self.assertEqual((p["title_he"], p["title_en"]), ("מהיר ועצבני", "Fast"))
        self.assertEqual(mparse.parse("AC/DC Live.mkv")["title"], "AC/DC Live")        # no spaces around / : not a dual name
        self.fl.set_state("title_split_dual", "off")
        self.assertIn("\\", mparse.parse("Avengers \\ הנוקמים (2012).mkv")["title_he"])

    def test_forgiving_search(self):
        from app import files as filelib
        db = self.hub.db
        db.x("INSERT INTO files(file_unique_id,file_id,name,kind,chat_id,message_id) "
             "VALUES('u','f','Interstellar.2014.mkv','video',1,1)".replace("message_id)", "message_id,added)").replace("1,1)", "1,1,1)"))
        self.assertEqual(len(filelib.search(db, "interstellar")), 1)
        self.assertEqual(len(filelib.search(db, "interstellarr")), 1)                    # one letter too many
        self.fl.set_state("search_typo_tolerance", "off")
        self.assertEqual(filelib.search(db, "interstellarr"), [])

    def test_daily_download_limit(self):
        jobs = self.hub.jobs
        self.fl.set_state("daily_dl_limit", "on")
        self.fl.set_cfg("daily_dl_limit", limit=2)
        for _ in range(2):
            jobs._daily_limit(2)
        with self.assertRaises(JobError):
            jobs._daily_limit(2)
        jobs._daily_limit(1)                                                    # admins: no limit
        jobs._daily_limit(1)
        jobs._daily_limit(1)
        self.fl.set_state("daily_dl_limit", "off")
        jobs._daily_limit(2)                                                    # off: no limit

    def test_weekly_upkeep_cleans_old_counters_and_runs_once_a_week(self):
        from app.upkeep import weekly_upkeep
        db = self.hub.db
        db.meta_set("dlcount:2:2000-01-01", "4")
        db.meta_set(f"dlcount:2:{features.today()}", "1")
        asyncio.run(weekly_upkeep(self.hub))
        self.assertEqual(db.meta_get("dlcount:2:2000-01-01"), "")
        self.assertEqual(db.meta_get(f"dlcount:2:{features.today()}"), "1")
        db.meta_set("dlcount:2:2000-01-01", "4")
        asyncio.run(weekly_upkeep(self.hub))                                    # ran a moment ago: skipped
        self.assertEqual(db.meta_get("dlcount:2:2000-01-01"), "4")

    def test_home_cache_follows_switch(self):
        mv = self.hub.movies
        calls = []
        mv._home = lambda: calls.append(1) or {"stats": {"titles": 0}}
        mv.stats = lambda: {"titles": 0}
        mv.home()
        mv.home()
        self.assertEqual(len(calls), 1)
        self.fl.set_state("home_cache", "off")
        mv.home()
        self.assertEqual(len(calls), 2)


class BotSwitchTests(unittest.TestCase):
    def setUp(self):
        from app.bot import Bot
        self.hub = make_hub()
        self.bot = Bot(self.hub)

    def say(self, uid, text):
        asyncio.run(self.bot.on_message({"chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "x"},
                                         "text": text, "message_id": 1}))
        return [t for _c, t, _k in self.hub.tg.sent]

    def test_maintenance_mode(self):
        self.hub.features.set_state("maintenance_mode", "on")
        self.hub.features.set_cfg("maintenance_mode", text="חוזרים בעוד שעה")
        self.assertEqual(self.say(2, "/start"), ["חוזרים בעוד שעה"])           # a regular user is told
        self.hub.tg.sent.clear()
        self.assertNotIn("חוזרים בעוד שעה", self.say(1, "/about"))             # an admin carries on

    def test_about_shows_credits(self):
        out = "\n".join(self.say(2, "/about"))
        self.assertIn("Yy15Aa26", out)
        self.assertIn("מר ✖️✖️✖️✖️", out)

    def test_feat_command_is_for_admins_and_works(self):
        self.say(1, "/feat kids_mode on")
        self.assertTrue(self.hub.features.on("kids_mode"))
        self.say(1, "/feat kids_mode cancel")
        self.assertEqual(self.hub.features.state("kids_mode"), "cancelled")
        self.say(1, "/feat daily_dl_limit limit 9")
        self.assertEqual(self.hub.features.cfg("daily_dl_limit", "limit"), 9)
        self.say(2, "/feat kids_mode on")                                       # a regular user cannot
        self.assertEqual(self.hub.features.state("kids_mode"), "cancelled")

    def test_admin_screens_fit_telegram_limits(self):
        from app.admin_ui import AdminUI
        ui = AdminUI(self.hub, self.bot)
        shown = []

        async def say(chat, text, rows=None):
            shown.append((text, rows or []))
        ui.say = say

        async def walk():
            await ui.a_feat(1, 1, "")
            for cid in features.CATS:
                n = 0
                while True:
                    await ui.a_fc(1, 1, f"{cid}:{n}")
                    text, rows = shown[-1]
                    self.assertLess(len(text), 4096)
                    for row in rows:
                        for b in row:
                            self.assertLess(len(b["callback_data"].encode()), 64, b)
                    if not any(b["text"] == "▶️" for row in rows for b in row):
                        break
                    n += 1
            await ui.a_fd(1, 1, "kids_mode")
            await ui.a_fs(1, 1, "kids_mode:on")
        asyncio.run(walk())
        self.assertEqual(self.hub.features.state("kids_mode"), "on")


if __name__ == "__main__":
    unittest.main()
