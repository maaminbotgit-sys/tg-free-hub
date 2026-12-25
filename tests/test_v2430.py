"""2.43.0: every series knows how many episodes it has out of how many, season by season. A series with a missing
episode is hidden until it is whole (search shows why, with "show anyway"; an admin can show it to everyone); a season
that is still on the air never hides a series and is sorted in the storages once, when it ends. "🍿 נוספו" in 📣:
a whole title at once, one that is not whole waits, and "send now" tells the waiting ones."""
import asyncio
import json
import os
import sys
import time
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import vault as V  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(c):
    return asyncio.run(c)


class Base(unittest.TestCase):
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()
        self.addCleanup(self._gap.stop)
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.sx = self.hub.seasons

    def series(self, name, have, tmdb, last=None, status="Ended"):
        """have: {season: [episodes]}, tmdb: {season: episode count}."""
        eps = tuple((s, e) for s, es in have.items() for e in es)
        mid, sids = add_title(self.db, name, "series", eps)
        data = {"seasons": [{"n": n, "episodes": c} for n, c in tmdb.items()], "status": status,
                "last_aired": {"s": last[0], "e": last[1]} if last else None}
        if last is None:
            data.pop("last_aired")
        self.db.x("INSERT OR REPLACE INTO movie_extra(movie_id,data,fetched) VALUES(?,?,?)", (mid, json.dumps(data), time.time()))
        self.sx.refresh([mid])
        return mid


# ================================================================================================ the status
class StatusTests(Base):
    def test_season_by_season(self):
        mid = self.series("Wolf", {1: range(1, 14), 2: range(1, 14), 3: range(1, 14)}, {1: 13, 2: 13, 3: 14}, last=(3, 14))
        st = self.sx.status(mid)
        self.assertEqual(st["state"], "missing")
        self.assertEqual((st["have"], st["need"]), (39, 40))
        lines = self.sx.season_lines(st)
        self.assertEqual(lines[0], "✅ עונה 1: יש 13 מתוך 13")
        self.assertEqual(lines[2], "❌ עונה 3: יש 13 מתוך 14 · חסרים: 14")

    def test_a_season_on_the_air_is_not_missing(self):
        mid = self.series("Airing", {1: range(1, 11), 2: [1, 2, 4]}, {1: 10, 2: 10}, last=(2, 4), status="Returning Series")
        st = self.sx.status(mid)
        self.assertEqual(st["state"], "full")                                 # episode 3 may simply not be in yet
        self.assertTrue(st["airing"])
        self.assertIn("📡 עונה 2: יש 3 מתוך 4 ששודרו (מתוך 10)", self.sx.season_lines(st)[1])

    def test_not_aired_yet_and_unknown(self):
        mid = self.series("Next", {1: range(1, 9)}, {1: 8, 2: 8}, last=(1, 8), status="Returning Series")
        self.assertEqual(self.sx.status(mid)["state"], "full")              # season 2 was not on the air
        old = self.series("Old", {1: range(1, 6)}, {1: 10}, last=None, status="")
        self.assertEqual(self.sx.status(old)["state"], "full")              # the last season, unknown: up to what we have
        none = add_title(self.db, "NoTmdb", "series", ((1, 1),))[0]
        self.sx.refresh([none])
        self.assertEqual(self.sx.status(none)["state"], "unknown")


# ================================================================================================ hiding
class HideTests(Base):
    def test_hidden_revealed_and_forced(self):
        mid = self.series("Wolf", {1: [1, 2]}, {1: 3})
        rs = self.hub.restrict
        self.assertIn(mid, rs.blocked(5))
        self.sx.reveal(5, mid)
        self.assertNotIn(mid, rs.blocked(5))                                 # this user asked to see it
        self.assertIn(mid, rs.blocked(6))                                    # the others still don't
        self.sx.force(mid, 1)
        self.assertNotIn(mid, rs.blocked(6))
        self.sx.force(mid, 1, show=False)
        self.assertIn(mid, rs.blocked(6))

    def test_switch_off_shows_everything(self):
        mid = self.series("Wolf", {1: [1, 2]}, {1: 3})
        self.hub.features.set_state("series_complete", "off")
        self.sx.changed()
        self.assertNotIn(mid, self.hub.restrict.blocked(5))

    def test_whole_again_when_the_episode_comes(self):
        mid = self.series("Wolf", {1: [1, 2]}, {1: 3})
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,name,size,season,episode,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (mid, "g:-1001:999", "grp", -1001, 999, "Wolf.S01E03.mkv", 100, 1, 3, time.time()))
        self.sx.refresh([mid])
        self.assertNotIn(mid, self.hub.restrict.blocked(5))

    def test_search_card_in_the_bot(self):
        mid = self.series("דם זאב", {1: range(1, 14), 3: range(1, 14)}, {1: 13, 3: 14})
        from app.bot import Bot
        bot = Bot(self.hub)
        sent = []

        async def send(chat, text, **kw):
            sent.append((text, kw.get("reply_markup")))
        bot._send = send
        run(bot.movies_search(5, 5, "דם זאב"))
        text, kb = sent[-1]
        self.assertIn("❌ הסדרה לא מוצגת, כי חסר פרק אחד", text)
        self.assertIn("❌ עונה 3: יש 13 מתוך 14 · חסרים: 14", text)
        datas = [b["callback_data"] for r in kb["inline_keyboard"] for b in r]
        self.assertEqual(datas[:3], [f"sx:show:{mid}", f"sx:chk:{mid}", f"sx:more:{mid}"])
        self.assertNotIn(f"sx:all:{mid}", datas)                              # not an admin
        bot.movie_callback = mock.AsyncMock()
        run(bot.series_callback(5, 5, f"sx:show:{mid}", "cb"))
        self.assertNotIn(mid, self.hub.restrict.blocked(5))
        bot.movie_callback.assert_awaited()

    def test_admin_list(self):
        self.series("A", {1: [1]}, {1: 3})
        self.series("B", {1: [1, 2, 3]}, {1: 3})
        rows, n = self.sx.admin_list()
        self.assertEqual((n, rows[0]["title"]), (1, "A"))

    def test_app_search_and_button(self):
        html = open(os.path.join(ROOT, "web", "movies.html"), encoding="utf-8").read()
        for s in ("r.partial", "partialSheet", "/api/movies/series-reveal", "👁 להציג בכל זאת"):
            self.assertIn(s, html)
        self.assertEqual(self.sx.matches("wolf", 5), [])
        mid = self.series("Wolfblood", {1: [1]}, {1: 3})
        self.assertEqual([m["id"] for m in self.sx.matches("wolf", 5)], [mid])


# ================================================================================================ the end of a season
class SeasonEndTests(Base):
    def test_sorted_once_when_the_season_ends(self):
        mid = self.series("Airing", {1: [1, 2]}, {1: 10}, last=(1, 2), status="Returning Series")
        self.db.x("INSERT INTO vp_posts(tkey,movie_id,chat_id,thread,post_id,toc_id,updated) VALUES('v',?,-1009,10,500,500,?)",
                  (mid, time.time()))
        self.assertTrue(self.sx.airing(mid))
        data = json.loads(self.db.one("SELECT data FROM movie_extra WHERE movie_id=?", (mid,))["data"])
        data["last_aired"], data["status"] = {"s": 1, "e": 10}, "Ended"
        self.db.x("UPDATE movie_extra SET data=? WHERE movie_id=?", (json.dumps(data), mid))
        self.sx.refresh([mid])
        self.assertFalse(self.sx.airing(mid))
        self.assertTrue(self.db.one("SELECT 1 FROM vp_resort WHERE tkey='v' AND movie_id=?", (mid,)))

    def test_no_weekly_resort_while_on_the_air(self):
        mid = self.series("Airing", {1: [1, 2]}, {1: 10}, last=(1, 2), status="Returning Series")
        self.vp.mark_resort("v", mid)
        rl = self.hub.relayout
        rl.rebuild = mock.AsyncMock(return_value=True)
        with mock.patch.object(self.vp, "scattered", return_value=True):
            run(rl.run_target(self.vp.target("v")))
        rl.rebuild.assert_not_awaited()


# ================================================================================================ 🍿 נוספו
class AddedTests(Base):
    def place(self, mid, sid):
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('v',?,?,?,-1009,?,?)",
                  (sid, mid, mid, 600 + sid, time.time()))

    def test_whole_at_once_waiting_ones_on_send_now(self):
        ag = self.hub.added
        self.hub.vault.news = mock.AsyncMock()
        old, os_ = add_title(self.db, "Old one", "movie", ((0, 0),))
        self.db.x("UPDATE movies SET added=? WHERE id=?", (time.time() - 5 * 86400, old))
        self.db.x("INSERT INTO vp_posts(tkey,movie_id,chat_id,thread,post_id,toc_id,updated) VALUES('v',?,-1009,10,700,700,?)",
                  (old, time.time()))
        self.place(old, os_[0])
        film, fs = add_title(self.db, "Film", "movie", ((0, 0),), year=2021)
        self.place(film, fs[0])
        part = self.series("Wolf", {1: [1, 2]}, {1: 3})
        self.place(part, self.db.one("SELECT id FROM movie_sources WHERE movie_id=?", (part,))["id"])
        self.assertEqual(ag.mode(), "now")
        self.assertEqual(run(ag.live()), 1)                                  # the old one was told before; Wolf waits
        text = self.hub.vault.news.await_args.args[0]
        self.assertIn("🍿 נוסף היום כותר אחד", text)
        self.assertIn("🎬 Film (2021)", text)
        self.assertNotIn("Wolf", text)
        self.assertNotIn("Old one", text)
        self.assertEqual(run(ag.live()), 0)                                  # told once
        self.assertEqual(run(ag.send(force=True, waiting=True)), 1)          # 📤 send now: the waiting ones
        self.assertIn("📺 Wolf (2010) · עוד לא מלא", self.hub.vault.news.await_args.args[0])

    def test_screen_and_modes(self):
        ag = self.hub.added
        text, kb = ag.screen()
        self.assertIn("מה נוסף למחסן", text)
        datas = [b["callback_data"] for r in kb["inline_keyboard"] for b in r]
        self.assertIn("ag:now", datas)
        self.assertIn("ag:m:6h", datas)
        ag.set_mode("6h")
        self.assertEqual(ag.mode(), "6h")
        self.assertTrue(any(b["callback_data"] == "ag:menu" for r in self.hub.vault.control_rows() for b in r))

    def test_switches(self):
        from app import features, newdefaults
        self.assertEqual(newdefaults.V2430_NEW, ["series_complete", "added_digest"])
        for k in newdefaults.V2430_NEW:
            self.assertIn(k, features.LIVE)


if __name__ == "__main__":
    unittest.main()
