"""2.34.0: title posts in the storage group (posts, separators, table of contents, 🔄 / 🔁), separator stickers, the
background copy and songs, the owner's private group, groups of chosen genres, our own categories, genre combinations,
actor pages, the owner's Asian sections, the phone's copy of the catalog - and 20.9: nobody but the owner gets restricted
or Asian content on any path."""
import asyncio
import gzip
import io
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import features, newdefaults, stickers, vault as V  # noqa: E402
from app.movies import genres as G  # noqa: E402
from app.restrict import ADULT, ASIA  # noqa: E402
from app.telegram import TGError  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OWNER = 777


def run(c):
    return asyncio.run(c)


class Resp:
    def __init__(self, body):
        self._b = body

    def json(self):
        return self._b


class TG:
    """A Telegram that answers like Telegram: message ids, photos, member counts, sticker sets."""

    def __init__(self):
        self.calls, self.sent, self.n = [], [], 1000
        self.members = 2
        self.fail: set[str] = set()
        self.base = "https://api/"
        self.posts = []
        tg = self

        class Client:
            async def post(self, url, data=None, files=None, timeout=0):
                tg.posts.append((url.rsplit("/", 1)[-1], data, sorted((files or {}).keys())))
                return Resp({"ok": True, "result": True})
        self.client = Client()

    async def call(self, method, **p):
        self.calls.append((method, p))
        if method in self.fail:
            raise TGError(method, "Bad Request: failed", 400)
        if method == "getChatMemberCount":
            return self.members
        if method == "getMe":
            return {"username": "hubbot"}
        if method == "getStickerSet":
            return {"stickers": [{"file_id": f"STK{i}"} for i in range(len(stickers.LABELS))]}
        if method == "getChat":
            return {"is_forum": False}
        if method.startswith(("send", "copy")):
            self.n += 1
            out = {"message_id": self.n, "chat": {"id": p.get("chat_id")}}
            if method == "sendPhoto":
                out["photo"] = [{"file_id": "P"}]
            return out
        return True

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        self.n += 1
        return {"message_id": self.n}

    async def call_files(self, method, files, **p):          # 2.39.0: uploads (the logo banner)
        return await self.call(method, **p, **{k: "UPLOAD:" + v[0] for k, v in files.items()})

    async def download(self, fid):
        return b""

    def of(self, method):
        return [p for m, p in self.calls if m == method]


def hub_with_vault():
    hub = make_hub()
    hub.tg = TG()
    hub.s.admin_ids = {1, OWNER}
    hub.restrict.see_user({"id": OWNER, "username": "yy15yy26"})
    hub.vault._save({"chat_id": -1009, "title": "מחסן", "topics": {k: i + 10 for i, (k, _n, _c) in enumerate(V.TOPICS)}, "control": 0})
    return hub


def add_title(db, title, kind="movie", eps=((0, 0),), rflags=0, region="", year=2010, poster="/p.jpg", file_row=True,
              quality="1080p", chat=-1001, enriched=1, tmdb_id=0):
    db.x("INSERT INTO movies(key,type,title,title_en,year,poster,overview,added,n_sources,rflags,region,enriched,tmdb_id) "
         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (f"{kind}:{title}", kind, title, title + " EN", year, poster, "תקציר", time.time(), len(eps), rflags, region, enriched, tmdb_id))
    mid = db.one("SELECT id FROM movies WHERE key=?", (f"{kind}:{title}",))["id"]
    sids = []
    for i, (s, e) in enumerate(eps):
        fr = 0
        if file_row:
            fr = db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(?,?,?,?,?,?,?,?)",
                      (5, mid * 100 + i, f"F{mid}_{i}", f"U{mid}_{i}", "video", f"{title}.{i}.mkv", 1000, int(time.time())))
        sids.append(db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, f"g:{chat}:{mid * 100 + i}", "grp", chat, mid * 100 + i, fr,
                                                             f"{title}.S{s}E{e}.mkv", 2 * 2**30, quality, s, e, time.time())))
    return mid, sids


class Fast:
    """No 3-second gap between messages in tests."""

    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()

    def tearDown(self):
        self._gap.stop()


# ---------------------------------------------------------------------------------------------- title posts
class PostsTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})        # text separators unless a test says otherwise

    def test_series_post_separators_files_and_toc(self):
        self.hub.features.set_state("posts_flat", "off")      # the layout before 2.40.3 (still there when switched off)
        mid, sids = add_title(self.db, "Show", "series", ((1, 2), (1, 1), (2, 1)))
        self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,18)", (mid,))
        n = run(self.vp.place_title("v", mid))
        self.assertEqual(n, 3)
        photo = self.tg.of("sendPhoto")[0]
        self.assertEqual((photo["chat_id"], photo["message_thread_id"]), (-1009, self.hub.vault.topic("series")))
        self.assertEqual(photo["photo"], "UPLOAD:banner.jpg")                     # 2.39.0: the logo banner, uploaded once
        self.assertIn("<b>Show</b> · Show EN · 2010", photo["caption"])
        self.assertIn("#דרמה", photo["caption"])                                   # genres as hashtags
        self.assertEqual([b["callback_data"] for b in photo["reply_markup"]["inline_keyboard"][0]], [f"vp:r:v:{mid}", f"vp:o:v:{mid}"])
        seps = [p["text"] for p in self.tg.of("sendMessage") if "━" in p.get("text", "")]
        self.assertEqual(seps, ["━━━━  עונה 1  ━━━━", "━━━━  עונה 2  ━━━━"])
        copies = self.tg.of("copyMessage")
        sep_ids = {r["label"]: r["msg_id"] for r in self.db.q("SELECT label, msg_id FROM vp_seps")}
        self.assertEqual([c["reply_parameters"]["message_id"] for c in copies], [sep_ids["עונה 1"], sep_ids["עונה 1"], sep_ids["עונה 2"]])
        self.assertTrue(copies[0]["caption"].startswith("Show (2010)\nS01E01"))       # the right order, also when added out of order
        toc = [p for p in self.tg.of("sendMessage") if "תוכן עניינים" in p.get("text", "")][0]
        self.assertIn('href="https://t.me/c/9/', toc["text"])
        self.assertIn("פ1", toc["text"])
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM vault_files WHERE ref LIKE 'src:%'")["c"], 3)   # the stream finds them
        self.assertEqual(run(self.vp.place_title("v", mid)), 0)                          # nothing twice

    def test_new_file_edits_post_and_toc_and_sticker_separators(self):
        self.hub.features.set_state("posts_flat", "off")      # the layout before 2.40.3 (still there when switched off)
        self.hub.stickers.ensure = mock.AsyncMock(return_value={"עונה 1": "S1", "עונה 2": "S2"})
        mid, sids = add_title(self.db, "Show", "series", ((1, 1),))
        run(self.vp.place_title("v", mid))
        self.assertEqual([p["sticker"] for p in self.tg.of("sendSticker")], ["S1"])
        self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(5,999,'F','U9','video','x',1,1)")
        fr = self.db.one("SELECT id FROM files WHERE file_unique_id='U9'")["id"]
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, "g:-1001:999", "grp", -1001, 999, fr, "Show.S2E1.mkv", 1, "720p", 2, 1, 1))
        self.assertEqual(run(self.vp.place_title("v", mid)), 1)
        self.assertEqual([p["sticker"] for p in self.tg.of("sendSticker")], ["S1", "S2"])
        self.assertTrue(any("עודכן:" in p["caption"] for p in self.tg.of("editMessageCaption")))
        self.assertTrue(self.tg.of("editMessageText"))                                     # the table of contents

    def test_restricted_only_in_the_owner_group_and_never_minors(self):
        mid, _ = add_title(self.db, "Adult", rflags=ADULT)
        self.assertEqual(run(self.vp.place_title("v", mid)), 0)                          # 20.6: never in the shared group
        self.assertEqual(self.tg.of("copyMessage"), [])
        self.tg.members = 3
        with self.assertRaises(Exception):
            run(self.vp.set_owner_group(-2002, "פרטי"))                                   # only the owner and the bot
        self.tg.members = 2
        run(self.vp.set_owner_group(-2002, "פרטי"))
        self.assertEqual(self.db.one("SELECT tkey FROM vp_queue WHERE movie_id=?", (mid,))["tkey"], "o")
        self.assertEqual(run(self.vp.place_title("o", mid)), 1)
        self.assertEqual(self.tg.of("copyMessage")[-1]["chat_id"], -2002)
        nm, _ = add_title(self.db, "Normal")
        self.assertEqual(run(self.vp.place_title("o", nm)), 0)                            # the private group: restricted only
        self.vp._members.clear()
        self.tg.members = 3                                                               # someone joined: nothing is sent
        mid2, _ = add_title(self.db, "Adult 2", rflags=ADULT)
        with self.assertRaises(Exception):
            run(self.vp.place_title("o", mid2))
        self.assertEqual(run(self.vp.run_queue())["files"], 0)
        minor, _ = add_title(self.db, "Bad", rflags=ADULT | 2)
        for t in self.vp.targets():
            self.assertFalse(self.vp.wants(t, minor))                                     # 20.8: never

    def test_reorder_and_refresh_and_admin_only(self):
        mid, sids = add_title(self.db, "Show", "series", ((1, 2),))
        run(self.vp.place_title("v", mid))
        self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(5,998,'F','U8','video','x',1,1)")
        fr = self.db.one("SELECT id FROM files WHERE file_unique_id='U8'")["id"]
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, "g:-1001:998", "grp", -1001, 998, fr, "Show.S1E1.mkv", 1, "720p", 1, 1, 1))
        run(self.vp.place_title("v", mid))
        # 2.36.0: episode 1 arrived after 2 -> the title was sent again in order at once
        self.assertFalse(self.vp.out_of_order("v", mid))
        self.assertTrue(self.tg.of("deleteMessages"))
        old = [r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files")]
        r = run(self.vp.reorder("v", mid))
        self.assertEqual(r["moved"], 2)
        self.assertFalse(self.vp.out_of_order("v", mid))
        deleted = [x for p in self.tg.of("deleteMessages") for x in p["message_ids"]]
        self.assertTrue(set(old) <= set(deleted))
        self.assertTrue(all(c["from_chat_id"] == -1009 for c in self.tg.of("copyMessage")[-2:]))    # copied from the group
        run(self.vp.on_callback(2, -1009, f"vp:r:v:{mid}", "cb"))
        self.assertEqual(self.tg.of("answerCallbackQuery")[-1]["text"], "רק מנהלי הבוט יכולים ללחוץ כאן.")
        self.hub.movies.personal.extra = mock.AsyncMock(return_value=None)
        r = run(self.vp.refresh_title("v", mid))
        self.assertFalse(r["reordered"])

    def test_bridge_only_in_background(self):
        mid, _ = add_title(self.db, "Group only", file_row=False)
        self.assertEqual(run(self.vp.place_title("v", mid)), 0)                          # the bot can't see it: waits
        self.hub.tguser.configured = lambda: True

        async def bridge(s):
            return self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) "
                             "VALUES(5,777,'FB','UB','video','x',1,1)")
        self.hub.movies.bridge_row = bridge
        self.assertEqual(run(self.vp.place_title("v", mid, bridge=True)), 1)

    def test_collections_one_post_in_order(self):
        a, _ = add_title(self.db, "Step Up", year=2006)
        b, _ = add_title(self.db, "Step Up 2", year=2008)
        for m in (a, b):
            self.db.x("INSERT INTO movie_extra(movie_id,data,fetched) VALUES(?,?,?)",
                      (m, json.dumps({"collection": {"id": 55, "name": "סטפ אפ"}, "cast": []}, ensure_ascii=False), time.time()))
        run(self.vp.place_title("v", b))
        run(self.vp.place_title("v", a))
        photos = self.tg.of("sendPhoto")
        self.assertEqual(len(photos), 3)                       # 2.39.0: the collection's post + a logo block per movie
        self.assertIn("סטפ אפ", photos[0]["caption"])
        self.assertTrue(all("🎞 קולקציה: סטפ אפ" in p["caption"] for p in photos[1:]))
        seps = {r["label"] for r in self.db.q("SELECT label FROM vp_seps WHERE movie_id=-55")}
        self.assertEqual(seps, {"סרט 1", "סרט 2"})

    def test_touch_and_build_hooks(self):
        mid, _ = add_title(self.db, "X")
        self.vp.touch(mid, prio=1)
        self.assertEqual(self.db.one("SELECT prio FROM vp_queue WHERE movie_id=?", (mid,))["prio"], 1)
        r = run(self.vp.run_queue(prio_only=True))
        self.assertEqual(r, {"titles": 1, "files": 1})
        other, _ = add_title(self.db, "Y")
        self.vp.touch_built([mid, other])                    # only titles that have a post (the rest: background copy)
        self.assertEqual({r["movie_id"] for r in self.db.q("SELECT movie_id FROM vp_queue")}, {mid})


class MirrorTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})

    def test_genre_group_gets_its_genres_only_and_never_restricted(self):
        run(self.vp.add_mirror(-3003, "קומדיות"))
        self.vp.set_mirror_genres(-3003, [35])
        com, _ = add_title(self.db, "Funny")
        dra, _ = add_title(self.db, "Sad")
        adl, _ = add_title(self.db, "Adult comedy", rflags=ADULT)
        kr, _ = add_title(self.db, "K comedy", rflags=ASIA, region="kr")
        for m, g in ((com, 35), (dra, 18), (adl, 35), (kr, 35)):
            self.db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,?)", (m, g))
        self.hub.restrict.changed()
        t = self.vp.target("m-3003")
        self.assertEqual([m for m in (com, dra, adl, kr) if self.vp.wants(t, m)], [com])
        self.hub.restrict.set_genre(OWNER, 35, ["user"])                 # hidden from users: not in a group either
        self.hub.restrict.changed()
        self.assertFalse(self.vp.wants(t, com))
        self.hub.restrict.set_genre(OWNER, 35, [])
        self.hub.restrict.changed()
        self.assertEqual(self.vp.fill_mirror(-3003), 1)
        run(self.vp.run_queue())
        self.assertEqual(self.tg.of("sendPhoto")[-1]["chat_id"], -3003)

    def test_role_offer_and_callbacks(self):
        upd = {"chat": {"id": -4004, "type": "supergroup", "title": "ק"}, "from": {"id": OWNER},
               "new_chat_member": {"status": "administrator"}}
        self.assertTrue(run(self.vp.on_my_chat_member(upd)))
        kb = self.tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
        self.assertEqual([r[0]["callback_data"] for r in kb], ["vr:o:-4004", "vr:m:-4004", "vr:no:-4004"])
        upd["from"] = {"id": 1}                                               # an admin who is not the owner: no private group
        run(self.vp.on_my_chat_member(upd))
        kb = self.tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
        self.assertNotIn("vr:o:-4004", [r[0]["callback_data"] for r in kb])
        run(self.vp.on_callback(1, 1, "vr:o:-4004", "c"))
        self.assertEqual(self.tg.of("answerCallbackQuery")[-1]["text"], "רק הבעלים.")
        run(self.vp.on_callback(1, 1, "vr:m:-4004", "c"))
        self.assertEqual([m["chat_id"] for m in self.vp.mirrors()], [-4004])
        run(self.vp.on_callback(1, 1, "vr:g:-4004:35", "c", 55))
        self.assertEqual(self.vp.mirrors()[0]["genres"], [35])
        self.assertEqual(self.tg.of("editMessageText")[-1]["message_id"], 55)


# ---------------------------------------------------------------------------------------------- background copy, songs
class CopyTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.tg = self.hub.db, self.hub.tg
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})
        self.vc = self.hub.vault_copy

    def test_daily_ceiling_popular_first_and_resume(self):
        """2.40.2: the ceiling counts only the files the personal account sends to the bot (a bridge)."""
        a, _ = add_title(self.db, "A", file_row=False)
        b, _ = add_title(self.db, "B", file_row=False)
        c, _ = add_title(self.db, "C", file_row=False)
        self.db.x("UPDATE movies SET send_count=9 WHERE id=?", (c,))
        n = [0]

        async def bridge_row(s):
            n[0] += 1
            return self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) "
                             "VALUES(5,?,?,?,?,?,?,?)", (9000 + n[0], f"B{n[0]}", f"BU{n[0]}", "video", "x.mkv", 1, 1))
        self.hub.movies.bridge_row = bridge_row
        self.hub.tguser.configured = lambda: True
        with mock.patch.object(features, "cfg", lambda k, f, d=None: {"per_day": 2, "gap": 0}.get(f, d)):
            self.assertEqual(run(self.vc.run_batch(10)), 2)
            first = [r["movie_id"] for r in self.db.q("SELECT movie_id FROM vp_files ORDER BY added")]
            self.assertEqual(first[0], c)                                     # the popular first
            self.assertEqual(self.vc.left_today(), 0)
            self.assertEqual(run(self.vc.run_batch(10)), 0)                   # the ceiling
            d, _ = add_title(self.db, "D")                                    # in the bot's library: no account needed
            self.assertEqual(run(self.vc.run_batch(10)), 1)                   # goes on past the ceiling
            self.assertEqual(self.vc.used_today(), 2)
        self.db.meta_set(f"vcopy:{self.vc._day()}", "0")
        self.assertEqual(run(self.vc.run_batch(10)), 1)                       # from where it stopped
        self.assertEqual(self.vc.waiting()["titles"], 0)
        _ = (a, b, d)

    def test_songs_to_music_topic_sets_in_their_thread(self):
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(music_tracks)").fetchall()}
        for i, shelf in enumerate(("", "sets")):
            self.db.x("INSERT INTO music_tracks(title,artist,album,status,file_id,chat_id,message_id,added,plays) VALUES(?,?,?,?,?,?,?,?,?)",
                      (f"Song {i}", "Artist", "Album", "ready", f"A{i}", 5, 50 + i, time.time(), i))
            if "shelf" in cols:
                self.db.x("UPDATE music_tracks SET shelf=? WHERE title=?", (shelf, f"Song {i}"))
        self.assertEqual(run(self.vc.songs(10)), 2)
        copies = self.tg.of("copyMessage")
        self.assertTrue(all(c["message_thread_id"] == self.hub.vault.topic("music") for c in copies))
        self.assertIn("Artist – Song", copies[0]["caption"])
        if "shelf" in cols:
            head = int(self.db.meta_get("vault_sets_head", "0"))
            self.assertTrue(any(c.get("reply_parameters", {}).get("message_id") == head for c in copies))
        self.assertEqual(run(self.vc.songs(10)), 0)


# ---------------------------------------------------------------------------------------------- stickers
class StickerTests(unittest.TestCase):
    def test_render_and_hebrew_without_bidi(self):
        from PIL import Image
        im = Image.open(io.BytesIO(stickers.render("עונה 12")))
        self.assertEqual((im.size, im.format), ((512, 512), "WEBP"))
        self.assertEqual(stickers.visual("עונה 12"), "12 הנוע")
        self.assertEqual(len(stickers.LABELS), 52)
        self.assertEqual(stickers.LABELS[-1], "מיוחדים")

    def test_set_is_made_once_owned_by_main_admin(self):
        hub = hub_with_vault()
        ids = run(hub.stickers.ensure())
        self.assertEqual(len(ids), 52)
        made = [p for p in hub.tg.posts if p[0] == "createNewStickerSet"][0]
        self.assertEqual(made[1]["user_id"], "1")
        self.assertTrue(made[1]["name"].endswith("_by_hubbot"))
        self.assertEqual(len(made[2]), 50)
        self.assertEqual(len([p for p in hub.tg.posts if p[0] == "addStickerToSet"]), 2)
        n = len(hub.tg.posts)
        self.assertEqual(run(hub.stickers.ensure())["עונה 1"], "STK0")
        self.assertEqual(len(hub.tg.posts), n)

    def test_failure_means_text_and_a_day_wait(self):
        hub = hub_with_vault()
        hub.tg.fail.add("getMe")
        self.assertEqual(run(hub.stickers.ensure()), {})
        hub.tg.fail.clear()
        self.assertEqual(run(hub.stickers.ensure()), {})                      # not again today


# ---------------------------------------------------------------------------------------------- categories, combos, actors, Asia
class CatsTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.hub.s.admin_ids = {1, OWNER}
        self.hub.restrict.see_user({"id": OWNER, "username": "yy15yy26"})
        self.db, self.cats = self.hub.db, self.hub.cats

    def test_haredi_by_caption_group_and_hand(self):
        cat = self.cats.all()[0]
        self.assertEqual(cat["name"], "חרדי")
        gid = cat["genre"]
        a, _ = add_title(self.db, "A", chat=-1)
        b, _ = add_title(self.db, "B", chat=-2)
        c, _ = add_title(self.db, "C", chat=-3)
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text) VALUES(-1,?,1,'d','סרט חרדי חדש לכל המשפחה')", (a * 100,))
        self.cats.set_chat(cat["id"], -2, True)
        self.assertEqual({r["movie_id"] for r in self.db.q("SELECT movie_id FROM movie_genres WHERE genre=?", (gid,))}, {a, b})
        self.cats.mark(cat["id"], c, 1)
        self.cats.mark(cat["id"], a, 0)
        self.assertEqual({r["movie_id"] for r in self.db.q("SELECT movie_id FROM movie_genres WHERE genre=?", (gid,))}, {b, c})
        self.assertEqual(G.name(gid), "חרדי")
        self.assertIn(gid, [g["id"] for g in self.hub.movies.genre_counts()])
        self.cats.refresh([a])                                               # a rebuild of one title keeps the hand marks
        self.assertEqual({r["movie_id"] for r in self.db.q("SELECT movie_id FROM movie_genres WHERE genre=?", (gid,))}, {b, c})

    def test_save_rules(self):
        c = self.cats.save(None, "קלאסיקות", "קלאסיקה, סרט קלאסי")
        self.assertEqual(c["words"], ["קלאסיקה", "סרט קלאסי"])
        for bad in ("קלאסיקות", "דרמה", "א"):
            with self.assertRaises(ValueError):
                self.cats.save(None, bad)
        self.cats.delete(c["id"])
        self.assertNotIn(c["genre"], G.CUSTOM)

    def test_parse_genres(self):
        p = self.cats.parse_genres
        self.assertEqual(p("דרמה קומדיה"), [18, 35])
        self.assertEqual(sorted(p("מדע בדיוני ואימה")), [27, 878])
        self.assertEqual(p("דרמה"), [])
        self.assertEqual(p("inception drama"), [])
        self.assertEqual(p("דרמה + קומדיה + מתח"), [18, 35, 53])

    def test_asia_owner_only(self):
        add_title(self.db, "K", region="kr", rflags=ASIA)
        self.assertEqual(self.cats.asia(OWNER)["regions"][0]["movies"], 1)
        for uid in (1, 2):
            with self.assertRaises(PermissionError):
                self.cats.asia(uid)
            with self.assertRaises(PermissionError):
                self.cats.region_where(uid, "kr")

    def test_person_full_filters(self):
        mine, _ = add_title(self.db, "Mine", tmdb_id=10)

        class T:
            async def get(self, path, **kw):
                return {"name": "שחקן", "profile_path": "/x.jpg", "combined_credits": {"cast": [
                    {"id": 10, "media_type": "movie", "title": "Mine", "release_date": "2010-01-01", "character": "A"},
                    {"id": 11, "media_type": "movie", "title": "Other", "release_date": "2012-01-01"},
                    {"id": 12, "media_type": "movie", "title": "Adult film", "adult": True},
                    {"id": 13, "media_type": "movie", "title": "Korean", "original_language": "ko", "release_date": "2015-01-01"}]}}
        self.hub.movies.tmdb = lambda: T()
        r = run(self.cats.person_full(5, 2))
        self.assertEqual([(c["title"], c["have"]) for c in r["credits"]], [("Other", False), ("Mine", True)])
        self.assertEqual(r["credits"][1]["id"], mine)
        r = run(self.cats.person_full(5, OWNER))
        self.assertIn("Korean", [c["title"] for c in r["credits"]])
        self.assertNotIn("Adult film", [c["title"] for c in r["credits"]])   # nobody


# ---------------------------------------------------------------------------------------------- web, phone copy, 20.9
class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fastapi_stub.install()
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            raise unittest.SkipTest("real FastAPI installed: covered by the app itself")

    def setUp(self):
        from app.main import create_app
        from tests.test_core_api import call
        self.call = call
        self.hub = make_hub()
        self.hub.s.admin_ids = {1, OWNER}
        self.hub.restrict.see_user({"id": OWNER, "username": "yy15yy26"})
        self.app = create_app(self.hub.s)
        self.app.state.hub = self.hub
        db = self.db = self.hub.db
        self.normal, _ = add_title(db, "Normal")
        self.both, _ = add_title(db, "Both")
        self.capt, _ = add_title(db, "Caption only", enriched=0)
        self.adult, _ = add_title(db, "Adult", rflags=ADULT)
        self.kr, _ = add_title(db, "Korean", rflags=ASIA, region="kr")
        for m, gs in ((self.normal, (18,)), (self.both, (18, 35)), (self.capt, (18, 35)), (self.adult, (18, 35, G.ADULT_ID)),
                      (self.kr, (18, 35))):
            for g in gs:
                db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,?)", (m, g))
        self.hub.restrict.changed()

    def req(self, method, url, uid=2, body=None):
        from app.restrict import as_viewer
        with as_viewer(uid):                                 # (the app's current_user binds the viewer the same way)
            return self.call(self.app, method, url, user={"id": uid, "is_admin": self.hub.is_admin(uid)}, body=body)

    def ids(self, res):
        return {x["id"] for x in res["items"]}

    def test_combo_typed_and_picked_tmdb_only(self):
        st, r = self.req("GET", "/api/movies/browse?genres=18,35")
        self.assertEqual(self.ids(r), {self.both})
        st, r = self.req("GET", "/api/movies/browse?q=" + "דרמה קומדיה")
        self.assertEqual(self.ids(r), {self.both})
        self.assertEqual([g["id"] for g in r["genres_combo"]], [18, 35])
        st, r = self.req("GET", "/api/movies/browse?genres=18,35", uid=OWNER)
        self.assertEqual(self.ids(r), {self.both, self.adult, self.kr})

    def test_genres_all(self):
        st, r = self.req("GET", "/api/movies/genres-all")
        got = {g["id"]: g for g in r["items"]}
        for g in G.ALL_TMDB:
            self.assertIn(g, got)
        self.assertEqual(got[35]["count"], 2)
        self.assertNotIn(G.ADULT_ID, got)
        self.assertTrue(any(g["kind"] == "custom" for g in r["items"]))
        st, r = self.req("GET", "/api/movies/genres-all", uid=OWNER)
        self.assertIn(G.ADULT_ID, {g["id"] for g in r["items"]})

    def test_phone_index_full_delta_gone_epoch(self):
        st, res = self.req("GET", "/api/movies/index")
        self.assertEqual(res.headers["Content-Encoding"], "gzip")
        d = json.loads(gzip.decompress(res.body))
        self.assertTrue(d["full"])
        self.assertEqual({x[0] for x in d["items"]}, {self.normal, self.both, self.capt})
        t, ep = d["t"], d["epoch"]
        self.db.x("UPDATE movies SET changed=1")            # (as if they were built long ago)
        t = 100.0
        self.db.x("UPDATE movies SET title='Renamed' WHERE id=?", (self.normal,))
        self.db.x("UPDATE movies SET hidden=1 WHERE id=?", (self.both,))
        st, res = self.req("GET", f"/api/movies/index?since={t}&epoch={ep}")
        d2 = json.loads(gzip.decompress(res.body))
        self.assertFalse(d2["full"])
        self.assertEqual([x[2] for x in d2["items"]], ["Renamed"])
        self.assertIn(self.both, d2["gone"])
        self.hub.restrict.set_genre(OWNER, 18, ["user"])                 # what this viewer may see changed: everything again
        st, res = self.req("GET", f"/api/movies/index?since={t}&epoch={ep}")
        self.assertTrue(json.loads(gzip.decompress(res.body))["full"])

    def test_iron_rule_nobody_but_the_owner(self):
        """20.9: user, admin and the main admin never get restricted or Asian content, on any path."""
        for uid in (2, OWNER and 1):
            st, r = self.req("GET", "/api/movies/browse?genres=18,35", uid=uid)
            self.assertFalse(self.ids(r) & {self.adult, self.kr})
            st, r = self.req("GET", "/api/movies/browse?q=Korean", uid=uid)
            self.assertFalse(self.ids(r) & {self.kr})
            st, r = self.req("GET", "/api/movies/browse?region=kr", uid=uid)
            self.assertEqual(st, 404)
            st, r = self.req("GET", "/api/movies/asia", uid=uid)
            self.assertEqual(st, 404)
            st, r = self.req("GET", f"/api/movies/browse?genre={G.ADULT_ID}", uid=uid)
            self.assertFalse(self.ids(r) & {self.adult, self.kr})
            st, res = self.req("GET", "/api/movies/index", uid=uid)
            items = {x[0] for x in json.loads(gzip.decompress(res.body))["items"]}
            self.assertFalse(items & {self.adult, self.kr})
        st, r = self.req("GET", "/api/movies/browse?region=kr", uid=OWNER)
        self.assertEqual(self.ids(r), {self.kr})

    def test_admin_routes(self):
        st, r = self.req("GET", "/api/admin/categories", uid=1)
        self.assertEqual(r["items"][0]["name"], "חרדי")
        st, r = self.req("POST", "/api/admin/categories", uid=1, body={"name": "סטנדאפ", "words": ["סטנדאפ"]})
        self.assertEqual(st, 200)
        st, r = self.req("POST", "/api/admin/categories", uid=1, body={"name": "סטנדאפ"})
        self.assertEqual(st, 400)
        st, r = self.req("GET", "/api/admin/vault-copy", uid=1)
        self.assertIn("waiting", r)


class SwitchTests(unittest.TestCase):
    def test_registered_on_by_default(self):
        hub = make_hub()
        for k in newdefaults.V234_NEW:
            self.assertTrue(hub.core.reg.has(k), k)
            self.assertIn(k, features.LIVE)
            self.assertIn(k, features.DEFAULT_ON)
        self.assertEqual(features.CFG_DEFAULTS["vault_bg_copy"]["per_day"], 150)

    def test_pages_load_the_new_scripts(self):
        page = (ROOT / "web/movies.html").read_text(encoding="utf-8")
        self.assertIn('src="core/mindex.js"', page)
        self.assertIn("comboPicker", page)
        self.assertIn("openAsia", page)
        self.assertIn('src="core/vault-x.js"', (ROOT / "web/index.html").read_text(encoding="utf-8"))
        self.assertIn("lrclib.net/api/get", (ROOT / "web/music.html").read_text(encoding="utf-8"))
        self.assertTrue(re.search(r"home_groups_tab", page))


if __name__ == "__main__":
    unittest.main()
