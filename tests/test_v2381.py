"""2.38.1: the movies screen never stays on "טוען". A big catalog is counted once, on its own thread and its own
connection (never behind the bot's lock, never in the queue of the scans), and the numbers are kept in the database,
so after a restart or an update they show at once."""
import asyncio
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402,F401

_httpx_stub.install()
from tests.test_v234 import add_title  # noqa: E402
from tests.test_v238 import file_hub  # noqa: E402
from app.bot import Bot  # noqa: E402


class BigCatalogTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.hub = file_hub(self.d)
        for i in range(5):
            add_title(self.hub.db, f"סרט {i}")
        self.mv = self.hub.movies

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def slow(self, s=1.2):
        real = type(self.mv)._stats

        def slow_stats(mv):
            time.sleep(s)
            return real(mv)
        return mock.patch.object(type(self.mv), "_stats", slow_stats)

    def test_big_catalog_answers_at_once_and_counts_in_the_background(self):
        with self.slow():
            st = self.mv.stats()                          # the first time ever: counted (nothing to show yet)
            self.assertEqual(st["titles"], 5)
            add_title(self.hub.db, "חדש")
            self.mv._home_hit = None                      # the catalog changed
            t0 = time.time()
            st = self.mv.stats()
            self.assertLess(time.time() - t0, 0.3)        # the numbers seen last, at once
            self.assertEqual(st["titles"], 5)
            for _ in range(60):
                time.sleep(0.05)
                if self.mv.stats_known()["titles"] == 6:
                    break
            self.assertEqual(self.mv.stats_known()["titles"], 6)   # counted again, on its own thread

    def test_numbers_survive_a_restart(self):
        self.mv.stats()
        hub2 = file_hub(self.d)                           # the bot started again on the same database
        known = hub2.movies.stats_known()
        self.assertIsNotNone(known)
        self.assertEqual(known["titles"], 5)

    def test_slow_count_after_restart_is_not_done_on_the_callers_thread(self):
        with self.slow():
            self.mv.stats()
        hub2 = file_hub(self.d)
        with self.slow():
            t0 = time.time()
            st = hub2.movies.stats()
            self.assertLess(time.time() - t0, 0.3)
            self.assertEqual(st["titles"], 5)

    def test_count_does_not_hold_the_bots_lock(self):
        db = self.hub.db
        seen = []
        real = db._reader

        def reader():
            seen.append(db._lock._is_owned())
            return real()
        with mock.patch.object(db, "_reader", reader):
            self.mv._stats()
            self.mv.genre_counts()
        self.assertTrue(seen)
        self.assertFalse(any(seen))

    def test_fresh_runs_on_its_own_thread(self):
        names = []
        real = type(self.mv)._stats

        def spy(mv):
            names.append(threading.current_thread().name)
            return real(mv)
        with mock.patch.object(type(self.mv), "_stats", spy):
            st, g = asyncio.run(self.mv.stats_fresh())
        self.assertEqual(st["titles"], 5)
        self.assertTrue(names and all(n.startswith("mvstats") for n in names))

    def test_small_catalog_is_still_exact(self):
        self.mv.stats()
        add_title(self.hub.db, "עוד")
        self.mv._home_hit = None
        self.assertEqual(self.mv.stats()["titles"], 6)    # fast: counted right away, as before


class ScreenTests(unittest.TestCase):
    def test_text_without_numbers_never_says_loading(self):
        bot = Bot(file_hub(tempfile.mkdtemp()))
        txt = bot._movies_text(None, None, True, False)
        self.assertNotIn("טוען", txt)
        self.assertIn("/movies", txt)
        self.assertIn("טוען", bot._movies_text(None, None, True, True))

    def test_screen_gives_up_waiting(self):
        hub = file_hub(tempfile.mkdtemp())
        bot = Bot(hub)
        frames = []

        def live(chat, mid, render, **kw):
            frames.append(render)

        never = asyncio.Event()

        async def stuck():
            await never.wait()

        async def main():
            bot._send = mock.AsyncMock(return_value=11)
            hub.movies.stats_known = lambda: None
            hub.movies.stats_fresh = stuck
            hub.cards.live = live
            hub.cards.poke = lambda *a, **k: None
            await bot.movies_home(7, 7)
            render = frames.pop()
            out = [await render() for _ in range(3)]
            never.set()
            return out
        out = asyncio.run(main())
        self.assertIn("טוען", out[0].text)
        self.assertNotIn("טוען", out[1].text)             # 10 seconds: the screen without the numbers
        self.assertTrue(out[1].done)


if __name__ == "__main__":
    unittest.main()
