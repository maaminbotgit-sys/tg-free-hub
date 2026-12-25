"""2.42.1: the table of contents inside a post is a switch, off by default. Off: the post says how many files there are,
and a season's post also how many episodes and which season. Every post that already exists gets its caption again in
the background, once - and again whenever the switch is changed."""
import asyncio
import json
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import vault as V  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class Base(unittest.TestCase):
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()
        self.addCleanup(self._gap.stop)
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})

    def title(self, name, kind, eps):
        """A title whose files are really different (different sizes and names), so none of them is a twin."""
        mid, sids = add_title(self.db, name, kind, eps)
        for i, sid in enumerate(sids):
            self.db.x("UPDATE movie_sources SET size=?, name=? WHERE id=?", ((i + 1) * 700 * 2**20, f"{name}.{i}.part{i}.mkv", sid))
        return mid, sids

    def captions(self):
        return [p.get("caption") or p.get("text") or "" for m, p in self.tg.calls
                if m in ("sendPhoto", "sendMessage", "editMessageCaption", "editMessageText")]


class CountsTests(Base):
    def test_off_by_default_and_listed_with_the_new_ones(self):
        from app import features, newdefaults
        self.assertFalse(self.hub.features.on("posts_toc"))
        self.assertIn("posts_toc", features.LIVE)
        self.assertIn("posts_toc", newdefaults.KEEP_OFF)
        self.assertNotIn("posts_toc", newdefaults.ALL_ON)
        self.assertIn("posts_toc", next(g for g in newdefaults.GROUPS if g[0] == "v240")[3])

    def test_movie_post_says_how_many_files(self):
        mid, _ = self.title("Film", "movie", ((0, 0), (0, 0), (0, 0)))
        run(self.vp.place_title("v", mid))
        caps = self.captions()
        self.assertTrue(any("📁 <b>3 קבצים</b>" in c for c in caps))
        self.assertFalse(any("תוכן עניינים" in c for c in caps))
        self.assertFalse(any('href="https://t.me/c/' in c for c in caps))      # no link to every file

    def test_season_post_says_season_episodes_and_files(self):
        mid, _ = self.title("Show", "series", ((1, 1), (1, 2), (1, 2), (2, 1)))
        run(self.vp.place_title("v", mid))
        caps = self.captions()
        self.assertTrue(any("📺 <b>עונה 1</b> · 2 פרקים · 3 קבצים" in c for c in caps))
        self.assertTrue(any("📺 <b>עונה 2</b> · פרק אחד · קובץ אחד" in c for c in caps))
        self.assertFalse(any("פרקים בעונה" in c for c in caps))                # the old table of contents' title

    def test_switch_on_brings_the_table_of_contents_back(self):
        self.hub.features.set_state("posts_toc", "on")
        mid, _ = self.title("Film", "movie", ((0, 0), (0, 0)))
        run(self.vp.place_title("v", mid))
        self.assertTrue(any("תוכן עניינים" in c for c in self.captions()))

    def test_existing_posts_get_their_caption_again_once_per_change(self):
        self.hub.features.set_state("posts_toc", "on")
        mids = [self.title(f"Film {i}", "movie", ((0, 0), (0, 0)))[0] for i in range(3)]
        for m in mids:
            run(self.vp.place_title("v", m))
        self.hub.features.set_state("posts_toc", "off")
        rl = self.hub.relayout
        t = self.vp.target("v")
        self.assertTrue(rl.recap_due("v"))
        self.tg.calls.clear()
        while rl.recap_due("v"):
            run(rl.recaption(t))
        edits = [p for m, p in self.tg.calls if m in ("editMessageCaption", "editMessageText")]
        self.assertEqual(len(edits), 3)
        self.assertTrue(all("קבצים" in (p.get("caption") or p.get("text")) and "תוכן עניינים" not in
                            (p.get("caption") or p.get("text")) for p in edits))
        self.assertTrue(json.loads(self.db.meta_get("recap:v", "{}"))["done"])
        self.hub.features.set_state("posts_toc", "on")                        # changed again: a new pass
        self.assertTrue(rl.recap_due("v"))


if __name__ == "__main__":
    unittest.main()
