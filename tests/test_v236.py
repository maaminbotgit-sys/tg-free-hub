"""2.36.0: files in quality order in the storage group (4K first), the duplicates banner (all of them, delete one copy,
never back with a rebuild), AI keys pasted alone (Groq, Cloudflare + Account ID in a separate message), the movies
screen that answers at once, and the app that opens from the copy on the phone."""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.ai.presets import detect_preset, key_problem, split_account  # noqa: E402
from app.ai.router import AIRouter  # noqa: E402
from app.vault_posts import q_rank  # noqa: E402
from tests.test_core import FakeClient  # noqa: E402
from tests.test_features import make_hub, ok  # noqa: E402
from tests.test_v234 import Fast, add_title, hub_with_vault  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CF_TOKEN = "cfut_" + "A1b2C3d4E5" * 4 + "x9y8"
CF_ACCOUNT = "0123456789abcdef0123456789abcdef"


def run(c):
    return asyncio.run(c)


class QualityOrderTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})
        self.hub.features.set_cfg("quality_order_dir", dir="desc")        # 2.39.0: asc is the default; these test desc

    def test_rank(self):
        self.assertGreater(q_rank("4K"), q_rank("1080p"))
        self.assertEqual(q_rank("2160P"), q_rank("4K"))
        self.assertGreater(q_rank("720p"), q_rank("WEBRip"))
        self.assertGreater(q_rank("WEBRip"), q_rank(""))

    def _quality_order(self, mid):
        rows = self.db.q("SELECT s.quality FROM vp_files f JOIN movie_sources s ON s.id=f.source_id "
                         "WHERE f.tkey='v' AND f.post=? ORDER BY f.msg_id", (mid,))
        return [r["quality"] for r in rows]

    def test_better_copy_later_goes_first(self):
        mid, _ = add_title(self.db, "Heat", quality="720p")
        run(self.vp.place_title("v", mid))
        fr = self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(5,990,'F4','U4','video','x',1,1)")
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, "g:-1001:990", "grp", -1001, 990, fr, "Heat.2160p.mkv", 1, "4K", 0, 0, 1))
        run(self.vp.place_title("v", mid))
        self.assertEqual(self._quality_order(mid), ["4K", "720p"])
        self.assertFalse(self.vp.out_of_order("v", mid))

    def test_same_quality_twice_is_not_out_of_order(self):
        mid, _ = add_title(self.db, "Alien", quality="1080p")
        run(self.vp.place_title("v", mid))
        fr = self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(5,991,'F5','U5','video','x',1,1)")
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, "g:-1001:991", "grp", -1001, 991, fr, "Alien.b.mkv", 1, "1080p", 0, 0, 1))
        run(self.vp.place_title("v", mid))
        self.assertFalse(self.tg.of("deleteMessages"))                       # nothing sent again for an equal copy

    def test_sweep_puts_old_posts_in_order(self):
        mid, _ = add_title(self.db, "Old", quality="480p")
        run(self.vp.place_title("v", mid))
        sid = self.db.one("SELECT id FROM movie_sources WHERE movie_id=?", (mid,))["id"]
        fr = self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(5,992,'F6','U6','video','x',1,1)")
        nid = self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, "g:-1001:992", "grp", -1001, 992, fr, "Old.4K.mkv", 1, "4K", 0, 0, 1))
        # as it was before 2.36.0: the better copy placed under the old one
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) VALUES('v',?,?,?,?,?,?,1)",
                  (nid, mid, mid, -1009, 99999, ""))
        self.assertTrue(self.vp.out_of_order("v", mid), sid)
        self.assertEqual(run(self.vp.quality_sweep()), 1)
        self.assertEqual(self._quality_order(mid), ["4K", "480p"])
        self.assertEqual(run(self.vp.quality_sweep()), 0)
        self.assertEqual(self.db.meta_get(self.vp.SWEEP_META, ""), "1")


class DupsTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.tg, self.d = self.hub.db, self.hub.tg, self.hub.dups

    def _three(self):
        mid, sids = add_title(self.db, "Twice", quality="1080p")
        for i in (1, 2):
            sids.append(self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, f"g:-1002:{i}", "grp", -1002, i, 0, f"Twice.{i}.mkv",
                                                                      i, "1080p", 0, 0, 1)))
        return mid, sids

    def test_banner_shows_all_and_deletes_one_copy(self):
        mid, sids = self._three()
        run(self.d.on_callback(1, -1009, "vt:dups", "cb1"))
        msgs = [p for p in self.tg.of("sendMessage") if p.get("text", "").startswith("♊")]
        self.assertEqual(len(msgs), 1)
        kb = msgs[0]["reply_markup"]["inline_keyboard"]
        self.assertEqual([b["text"] for b in kb[0]], ["🗑 1", "🗑 2", "🗑 3"])
        g = kb[0][2]["callback_data"].split(":")[2]
        self.d.listed.clear()                                                     # a restart: the list is still known
        run(self.d.on_callback(1, -1009, f"vt:di:{g}:{sids[2]}", "cb2"))
        left = {r["id"] for r in self.db.q("SELECT id FROM movie_sources WHERE movie_id=?", (mid,))}
        self.assertEqual(left, {sids[0], sids[1]})
        self.assertEqual(self.db.one("SELECT ref FROM dup_gone")["ref"], "g:-1002:2")
        # the same file in a rebuild never comes back
        cur = self.db.conn.cursor()
        self.assertEqual(self.hub.movies._upsert(cur, {"title": "Twice", "title_en": "Twice", "title_he": "", "type": "movie",
                                                       "year": 2010, "quality": "1080p", "season": 0, "episode": 0, "part": 0},
                                                 [], {"ref": "g:-1002:2", "src": "grp", "chat_id": -1002, "msg_id": 2, "file_row": 0,
                                                      "name": "x", "size": 1, "duration": 0, "ts": 1}), 0)

    def test_never_the_last_copy(self):
        mid, sids = self._three()
        gone = self.d.delete(sids, 1)
        self.assertEqual(len(gone), 2)
        self.assertEqual(self.d.delete(sids, 1, only=[i for i in sids if i not in gone]), [])

    def test_banner_comes_back_pinned(self):
        v = self.hub.vault
        run(v.ensure_control())
        self.assertTrue(self.tg.of("pinChatMessage"))
        kb = self.tg.of("sendMessage")[-1]["reply_markup"]["inline_keyboard"]
        self.assertIn("vt:dups", [b["callback_data"] for row in kb for b in row])


class KeyTests(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(detect_preset("gsk_" + "a" * 40), "groq")
        self.assertEqual(detect_preset(CF_TOKEN), "cloudflare")
        self.assertEqual(detect_preset("cfat_" + "b" * 44), "cloudflare")
        self.assertIsNone(detect_preset("sk-" + "c" * 40))                     # OpenAI or DeepSeek: not guessed
        self.assertEqual(split_account(f"{CF_ACCOUNT}:{CF_TOKEN}"), (CF_ACCOUNT, CF_TOKEN))
        self.assertEqual(key_problem("cloudflare", f"{CF_ACCOUNT}:{CF_TOKEN}"), "")
        self.assertIn("Account ID", key_problem("cloudflare", CF_TOKEN))

    def test_cloudflare_endpoint(self):
        http = FakeClient([(f"/accounts/{CF_ACCOUNT}/ai/v1/chat/completions", [ok("ענן")])])
        hub = make_hub()
        r = AIRouter(hub.db, "k", http, 5)
        r.add_from_preset("cloudflare", f"{CF_ACCOUNT}:{CF_TOKEN}")
        res = run(r.chat([{"role": "user", "content": "היי"}]))
        self.assertEqual(res.text, "ענן")
        self.assertEqual(http.calls[-1]["headers"]["Authorization"], f"Bearer {CF_TOKEN}")      # the token only
        hint = hub.db.one("SELECT hint FROM api_keys")["hint"]
        self.assertTrue(hint.startswith("cfut"))

    def test_pasted_keys(self):
        hub = make_hub()
        from app.bot import Bot
        bot = Bot(hub)
        kp = bot.keypaste
        self.assertTrue(kp.wants(1, "gsk_" + "Q" * 40))
        self.assertFalse(kp.wants(1, "שלום מה נשמע"))
        self.assertFalse(kp.wants(1, "/addkey groq x"))
        run(kp.handle(1, 1, "gsk_" + "Q" * 40, 5))
        self.assertEqual(hub.db.one("SELECT name FROM providers WHERE name='groq'")["name"], "groq")
        self.assertTrue(kp.wants(1, CF_TOKEN))
        run(kp.handle(1, 1, CF_TOKEN, 6))                                       # the token first...
        self.assertIsNone(hub.db.one("SELECT 1 FROM providers WHERE name='cloudflare'"))
        self.assertTrue(kp.wants(1, CF_ACCOUNT))
        run(kp.handle(1, 1, CF_ACCOUNT, 7))                                     # ...then the Account ID, separately
        self.assertIsNotNone(hub.db.one("SELECT 1 FROM providers WHERE name='cloudflare'"))
        deleted = [p["message_id"] for m, p in hub.tg.calls if m == "deleteMessage"]
        self.assertIn(5, deleted)                                               # the keys never stay in the chat
        self.assertIn(6, deleted)


class MoviesHomeTests(unittest.TestCase):
    def test_known_numbers_never_wait(self):
        hub = make_hub()
        mv = hub.movies
        self.assertIsNone(mv.stats_known())
        mv.stats()
        self.assertIsNotNone(mv.stats_known())
        st, g = run(mv.stats_fresh())
        self.assertIn("titles", st)

    def test_app_keeps_a_copy(self):
        page = (ROOT / "web" / "movies.html").read_text(encoding="utf-8")
        self.assertIn('src="core/mcache.js"', page)
        self.assertIn("MCache.get(ck)", page)
        self.assertTrue((ROOT / "web" / "core" / "mcache.js").exists())


if __name__ == "__main__":
    unittest.main()
