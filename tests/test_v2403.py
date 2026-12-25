"""2.40.3: a post per season, the files in order with no reply ("tag"), the table of contents inside the post (2 files
and more), episodes written "ע3 פ41" are episodes, the ones that became movies go back to their series, and every post made
before is rebuilt that way in the background (copied from the group itself, never the account, never the source groups)."""
import asyncio
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import vault as V  # noqa: E402
from app import vp_format as F  # noqa: E402
from app.movies import parse as P  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402

MB = 1024 * 1024


def run(c):
    return asyncio.run(c)


class Base(unittest.TestCase):
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()
        self.addCleanup(self._gap.stop)
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={"עונה 1": "S1", "עונה 2": "S2"})
        self.hub.features.set_state("posts_toc", "on")      # 2.42.1: the table of contents is a switch (off by default)

    def photos(self):
        return [p for m, p in self.tg.calls if m == "sendPhoto"]

    def copies(self):
        return [p for m, p in self.tg.calls if m in ("copyMessage", "copyMessages")]

    def caption_of(self, msg_id):
        """The last caption the post has (sent, then edited)."""
        cap = None
        for m, p in self.tg.calls:
            if m == "editMessageCaption" and p.get("message_id") == msg_id:
                cap = p["caption"]
        return cap


# ================================================================================================ names
class ParseTests(unittest.TestCase):
    def test_short_hebrew_season_and_episode(self):
        for name, want in (("האחיות המופלאות ע3 פ41 SR.mp4", ("האחיות המופלאות", 3, 41)),
                           ("האחיות המופלאות ע׳3 פ׳42.mkv", ("האחיות המופלאות", 3, 42)),
                           ("שם סדרה ע3פ7.mp4", ("שם סדרה", 3, 7)),
                           ("פאודה עונה 3 פרק 4.mkv", ("פאודה", 3, 4))):
            p = P.parse(name, "")
            self.assertEqual((p["title"], p["season"], p["episode"], p["type"]), (*want, "series"), name)

    def test_not_an_episode(self):
        self.assertEqual(P.parse("שבוע 3 בצבא.mp4", "")["type"], "movie")             # "ע" at the end of a word
        p = P.parse("סרט פ 2020.mp4", "")
        self.assertEqual((p["type"], p["year"]), ("movie", 2020))                        # a year is never an episode


# ================================================================================================ the new layout
class FlatTests(Base):
    def test_a_post_per_season_files_in_order_no_replies(self):
        mid, sids = add_title(self.db, "Show", "series", ((1, 2), (1, 1), (2, 1)))
        self.assertEqual(run(self.vp.place_title("v", mid)), 3)
        photos = self.photos()
        self.assertEqual(len(photos), 2)                                                    # season 1, season 2
        self.assertTrue(all("reply_parameters" not in p for p in photos))
        self.assertFalse(self.tg.of("sendSticker"))
        self.assertFalse([p for p in self.tg.of("sendMessage") if "━" in p.get("text", "")])
        copies = self.copies()
        self.assertEqual(len(copies), 3)
        self.assertTrue(all("reply_parameters" not in c for c in copies))                  # no tag
        self.assertTrue(copies[0]["caption"].startswith("Show (2010)\nS01E01"))            # in order
        self.assertTrue(copies[2]["caption"].startswith("Show (2010)\nS02E01"))
        ids = [m for m, p in self.tg.calls if m in ("sendPhoto", "copyMessage")]
        self.assertEqual(ids, ["sendPhoto", "copyMessage", "copyMessage", "sendPhoto", "copyMessage"])   # post, its files, post...
        seps = {r["label"]: r["msg_id"] for r in self.db.q("SELECT label, msg_id FROM vp_seps")}
        cap1, cap2 = self.caption_of(seps["עונה 1"]), self.caption_of(seps["עונה 2"])
        self.assertIn("📺 <b>עונה 1</b>", cap1)
        self.assertIn(">פ1</a> · <a", cap1)                                               # the table of contents, inside
        self.assertIn(">פ2</a>", cap1)
        self.assertNotIn("פ2", cap2.split("עונה 2")[1])
        self.assertLessEqual(F.visible_len(cap1), F.CAPTION_MAX)
        self.assertFalse([p for p in self.tg.of("sendMessage") if "תוכן עניינים" in p.get("text", "")])   # no message of its own
        post = self.db.one("SELECT * FROM vp_posts WHERE movie_id=?", (mid,))
        self.assertEqual((post["layout"], post["post_id"]), (2, seps["עונה 1"]))
        self.assertEqual(run(self.vp.place_title("v", mid)), 0)                            # nothing twice

    def test_one_file_no_table_of_contents_two_files_inside(self):
        mid, _ = add_title(self.db, "Solo")
        run(self.vp.place_title("v", mid))
        post = self.db.one("SELECT * FROM vp_posts WHERE movie_id=?", (mid,))
        cap = self.caption_of(post["post_id"]) or self.photos()[-1]["caption"]
        self.assertNotIn("📑", cap)
        mid2, sids = add_title(self.db, "Two", eps=((0, 0), (0, 0)))
        self.db.x("UPDATE movie_sources SET size=size+1, quality='720p', name='Two.720p.mkv' WHERE id=?", (sids[1],))
        run(self.vp.place_title("v", mid2))
        post2 = self.db.one("SELECT * FROM vp_posts WHERE movie_id=?", (mid2,))
        cap2 = self.caption_of(post2["post_id"])
        self.assertIn("📑 <b>תוכן עניינים</b> · 2 קבצים", cap2)
        self.assertEqual(cap2.count("<a href"), 2)

    def test_a_season_too_long_for_the_post(self):
        eps = tuple((1, e) for e in range(1, 201))
        mid, _ = add_title(self.db, "Long", "series", eps)
        run(self.vp.place_title("v", mid))
        sep = self.db.one("SELECT msg_id FROM vp_seps WHERE label='עונה 1'")["msg_id"]
        cap = self.caption_of(sep)
        self.assertLessEqual(F.visible_len(cap), F.CAPTION_MAX)
        more = [p["text"] for p in self.tg.of("sendMessage") if "המשך תוכן העניינים" in p.get("text", "")]
        self.assertEqual(len(more), 1)
        self.assertIn(">פ200</a>", more[0])
        self.assertNotIn("reply_parameters", self.tg.of("sendMessage")[-1])

    def add_ep(self, mid, ep, msg):
        fr = self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) "
                       "VALUES(5,?,?,?,'video','x',1,1)", (msg, f"F{msg}", f"U{msg}"))
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, f"g:-1001:{msg}", "grp", -1001, msg, fr, f"Late.S1E{ep}.mkv", 2 * 2**30,
                                                      "1080p", 1, ep, 1))

    def test_a_late_episode_goes_last_then_the_title_is_sent_again_in_one_block(self):
        mid, _ = add_title(self.db, "Late", "series", ((1, 1), (1, 2)))
        run(self.vp.place_title("v", mid))
        other, _ = add_title(self.db, "Other", "series", ((1, 1),))
        run(self.vp.place_title("v", other))                                               # another title after it
        self.add_ep(mid, 3, 7777)                                                          # a new episode, found today
        run(self.vp.place_title("v", mid))
        late = self.copies()[-1]
        self.assertNotIn("reply_parameters", late)                                         # at the end, no tag
        sep = self.db.one("SELECT msg_id FROM vp_seps WHERE movie_id=? AND label='עונה 1'", (mid,))["msg_id"]
        self.assertIn(">פ3</a>", self.caption_of(sep))                                    # the table of contents links to it
        self.assertTrue(self.db.one("SELECT 1 FROM vp_resort WHERE movie_id=?", (mid,)))
        self.assertTrue(self.vp.scattered("v", mid))
        old = [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files WHERE post=?", (mid,))] + [sep]
        other_msgs = [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files WHERE post=?", (other,))]
        run(self.hub.relayout.run_target(self.vp.target("v")))                             # the background sweep
        self.assertFalse(self.vp.scattered("v", mid))
        new = [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files WHERE post=?", (mid,))]
        self.assertEqual(len(new), 3)
        self.assertTrue(min(new) > max(old + other_msgs))                                 # one block, at the end
        deleted = [x for m, p in self.tg.calls if m == "deleteMessages" for x in p["message_ids"]]
        self.assertTrue(set(old) <= set(deleted))
        self.assertFalse(set(other_msgs) & set(deleted))

    def test_an_episode_out_of_order_is_put_in_place_at_once(self):
        mid, _ = add_title(self.db, "Order", "series", ((1, 1), (1, 3)))
        run(self.vp.place_title("v", mid))
        self.add_ep(mid, 2, 7778)
        run(self.vp.place_title("v", mid))
        eps = [r["episode"] for r in self.db.q("SELECT s.episode FROM vp_files f JOIN movie_sources s ON s.id=f.source_id "
                                                "WHERE f.post=? ORDER BY f.msg_id", (mid,))]
        self.assertEqual(eps, [1, 2, 3])
        self.assertTrue(all("reply_parameters" not in c for c in self.copies()))


# ================================================================================================ rebuilding what was there
class RebuildTests(Base):
    def test_old_posts_are_rebuilt_from_the_group_itself(self):
        self.hub.features.set_state("posts_flat", "off")
        mid, _ = add_title(self.db, "Old", "series", ((1, 1), (1, 2), (2, 1)))
        run(self.vp.place_title("v", mid))
        self.assertTrue(all("reply_parameters" in c for c in self.copies()))               # 2.39: tags
        old = self.vp._block_msgs("v", mid)
        self.assertEqual(self.db.one("SELECT layout FROM vp_posts")["layout"], 1)
        self.hub.features.set_state("posts_flat", "on")
        self.hub.movies.bridge_row = mock.AsyncMock(side_effect=AssertionError("never the account"))
        n0 = len(self.tg.calls)
        run(self.hub.relayout.run_target(self.vp.target("v")))
        after = self.tg.calls[n0:]
        copies = [p for m, p in after if m in ("copyMessage", "copyMessages")]
        self.assertTrue(copies and all(c["from_chat_id"] == -1009 for c in copies))      # from the storage group itself
        self.assertTrue(all("reply_parameters" not in c for c in copies))
        self.assertEqual(self.db.one("SELECT layout FROM vp_posts")["layout"], 2)
        self.assertEqual(len([1 for m, p in after if m == "sendPhoto"]), 2)                # a post per season
        deleted = [x for m, p in after if m == "deleteMessages" for x in p["message_ids"]]
        self.assertTrue(set(old) <= set(deleted))
        self.assertTrue(all(p["chat_id"] == -1009 for m, p in after if m == "deleteMessages"))   # never a source group
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM vp_files")["c"], 3)
        self.assertEqual(self.hub.relayout.left("v"), 0)
        self.assertIn("✅", self.hub.relayout.report_text())

    def test_episodes_that_became_movies_go_back_to_their_series(self):
        """The screenshot: "ע3 פ41" and "ע3 פ42" each a movie in 🎬 with a post of its own."""
        self.hub.features.set_state("episode_short_he", "off")                             # as 2.40.2 read them
        ids = []
        for ep in (41, 42):
            fr = self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) "
                           "VALUES(5,?,?,?,?,?,?,?)", (8000 + ep, f"E{ep}", f"UE{ep}", "video", f"האחיות ע3 פ{ep} SR.mp4", 300 * MB, 1))
            self.hub.movies.build()
            ids.append(fr)
        movies = self.db.q("SELECT id, type, title FROM movies WHERE hidden=0")
        self.assertEqual({m["type"] for m in movies}, {"movie"})
        self.assertEqual(len(movies), 2)
        for m in movies:
            run(self.vp.place_title("v", m["id"]))
        film_posts = {r["movie_id"]: r["post_id"] for r in self.db.q("SELECT * FROM vp_posts")}
        old_files = {r["source_id"]: r["msg_id"] for r in self.db.q("SELECT * FROM vp_files")}
        self.hub.features.set_state("episode_short_he", "on")
        r = self.hub.movies.reparse_episodes()
        self.assertEqual((r["moved"], r["hidden"]), (2, 2))
        series = self.db.one("SELECT * FROM movies WHERE type='series' AND hidden=0")
        self.assertEqual(series["title"], "האחיות")
        self.assertEqual(sorted((s["season"], s["episode"]) for s in self.db.q("SELECT * FROM movie_sources WHERE movie_id=?",
                                                                                (series["id"],))), [(3, 41), (3, 42)])
        n0 = len(self.tg.calls)
        self.vp.touch(series["id"])
        run(self.hub.relayout.run_target(self.vp.target("v")))
        after = self.tg.calls[n0:]
        copies = [p for m, p in after if m in ("copyMessage", "copyMessages")]
        self.assertEqual(sorted(c.get("message_id") for c in copies if "message_id" in c), sorted(old_files.values()))
        self.assertTrue(all(c["from_chat_id"] == -1009 for c in copies))                  # copied inside the group
        self.assertEqual(copies[0]["message_thread_id"], self.hub.vault.topic("series"))   # 📺, not 🎬
        deleted = {x for m, p in after if m == "deleteMessages" for x in p["message_ids"]}
        self.assertTrue(set(film_posts.values()) <= deleted)                              # the two "movie" posts went
        self.assertTrue(set(old_files.values()) <= deleted)                               # and their old copies
        self.assertEqual({r["movie_id"] for r in self.db.q("SELECT movie_id FROM vp_posts")}, {series["id"]})
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM vp_files WHERE post=?", (series["id"],))["c"], 2)
        self.assertFalse(self.db.q("SELECT * FROM vp_trash"))
        self.assertEqual(self.hub.movies.reparse_episodes()["moved"], 0)                  # only once

    def test_a_file_that_belongs_nowhere_is_kept(self):
        mid, sids = add_title(self.db, "Gone")
        run(self.vp.place_title("v", mid))
        fmsg = self.db.one("SELECT msg_id FROM vp_files")["msg_id"]
        self.db.x("DELETE FROM movie_sources WHERE movie_id=?", (mid,))
        run(self.hub.relayout.run_target(self.vp.target("v")))
        deleted = [x for m, p in self.tg.calls if m == "deleteMessages" for x in p["message_ids"]]
        self.assertNotIn(fmsg, deleted)                                                    # never the last copy
        self.assertFalse(self.db.q("SELECT * FROM vp_posts"))

    def test_the_loop_reads_episodes_again_once_then_rebuilds(self):
        self.hub.relayout.sleep = mock.AsyncMock(side_effect=[None, asyncio.CancelledError()])
        with mock.patch.object(self.hub.movies, "reparse_episodes", return_value={"moved": 3, "series": 1, "hidden": 3}) as rp:
            with self.assertRaises(asyncio.CancelledError):
                run(self.hub.relayout.loop())
        rp.assert_called_once()
        self.assertIn("3 פרקים", self.db.meta_get("relayout:moved"))


if __name__ == "__main__":
    unittest.main()
