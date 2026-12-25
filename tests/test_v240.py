"""2.40.0: smart duplicates in every storage target (skip before sending, clean the old ones, never the last copy, never
the source groups), captions without links, the speed (🐢 / ⚡ / 🚀) and the PEER_FLOOD brake, a runner for every target,
batches into topics, the scanning account's batch forward, going on after an update, the full scan (ranges, takeout,
the way per group), tolerant adult tags and the real quality label. No network: fake Telegram, fake accounts."""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import dup_ident as D  # noqa: E402
from app import features, vault as V  # noqa: E402
from app.caption_clean import clean_for_send, has_links, strip_links  # noqa: E402
from app.speed import is_restricted  # noqa: E402
from app.telegram import TGError  # noqa: E402
from tests.mock_tmdb import MockTMDB  # noqa: E402
from tests.test_features import make_hub  # noqa: E402
from tests.test_v234 import TG, add_title, hub_with_vault  # noqa: E402

MB = 1024 * 1024


def run(c):
    return asyncio.run(c)


class Fast:
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()

    def tearDown(self):
        self._gap.stop()


class TG2(TG):
    """Like TG, and copyMessages answers with a list (as Telegram does); deleteMessages / edits can be made to fail."""

    def __init__(self):
        super().__init__()
        self.skip_one = False

    async def call(self, method, **p):
        if method == "copyMessages":
            self.calls.append((method, p))
            if method in self.fail:
                raise TGError(method, "Bad Request: failed", 400)
            ids = list(p["message_ids"])
            if self.skip_one:
                ids = ids[:-1]
            out = []
            for _ in ids:
                self.n += 1
                out.append({"message_id": self.n})
            return out
        return await super().call(method, **p)


def source(db, mid, name, size, doc=0, msg=None, chat=-1001, season=0, episode=0, duration=0, width=0, height=0, quality="",
           file_row=True, n=[0]):
    """A source of a title, with its message in the scanned group (doc id, size in pixels)."""
    n[0] += 1
    msg = msg or 70000 + n[0]
    fr = 0
    if file_row:
        fr = db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(5,?,?,?,?,?,?,?)",
                  (msg, f"F{msg}", f"U{msg}", "video", name, size, int(time.time())))
    db.x("INSERT OR REPLACE INTO tg_messages(chat_id,msg_id,ts,date,kind,file_name,size,duration,doc_id,width,height) "
         "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (chat, msg, time.time(), "2024-01-01", "video", name, size, duration, doc, width, height))
    return db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,duration,ts) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (mid, f"g:{chat}:{msg}", "grp", chat, msg, fr, name, size, quality, season,
                                                     episode, duration, time.time()))


def bare_title(db, title, kind="movie"):
    db.x("INSERT INTO movies(key,type,title,title_en,year,poster,overview,added,n_sources,rflags,region,enriched,tmdb_id) "
         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"{kind}:{title}", kind, title, title, 2010, "/p.jpg", "", time.time(), 0, 0, "", 1, 0))
    return db.one("SELECT id FROM movies WHERE key=?", (f"{kind}:{title}",))["id"]


class FakeAccount:
    """A fake TgUser: configured, its client answers get_messages / delete_messages / edit_message / forwards."""

    def __init__(self, uid=900, messages=None):
        self.cl = SimpleNamespace()
        self.deleted, self.edited, self.requests = [], [], []
        self.messages = messages or {}
        me = SimpleNamespace(id=uid)
        acct = self

        async def get_messages(ent, ids=None, limit=None):
            if ids is None:
                return []
            return [acct.messages.get(i) for i in ids]

        async def delete_messages(ent, ids, revoke=True):
            acct.deleted.append((ent, list(ids)))

        async def edit_message(ent, mid, text, formatting_entities=None):
            acct.edited.append((ent, mid, text))

        async def get_me():
            return me

        async def call(req):
            acct.requests.append(req)
            return acct.answer(req)

        self.cl.get_messages, self.cl.delete_messages, self.cl.edit_message, self.cl.get_me = (
            get_messages, delete_messages, edit_message, get_me)
        self.cl.__call__ = call
        self.answer = lambda req: SimpleNamespace(updates=[])

        class Client:
            def __init__(s):
                s.get_messages, s.delete_messages, s.edit_message, s.get_me = get_messages, delete_messages, edit_message, get_me

            async def __call__(s, req):
                return await call(req)
        self.client_obj = Client()

    def configured(self):
        return True

    async def client(self):
        return self.client_obj

    async def peer(self, chat):
        return f"ENT{chat}"


# ================================================================================================ the rules
class RuleTests(unittest.TestCase):
    def f(self, **kw):
        base = {"movie_id": 1, "name": "", "size": 0, "season": 0, "episode": 0, "part": 0, "duration": 0, "doc": 0, "uid": ""}
        base.update(kw)
        return base

    def test_same_document_id(self):
        self.assertEqual(D.same_file(self.f(doc=5, size=10, name="a"), self.f(doc=5, size=99, name="b")), "doc")

    def test_same_name_same_size(self):
        self.assertEqual(D.same_file(self.f(name="Movie.2010.mkv", size=900), self.f(name=" movie.2010.MKV ", size=900)), "name_size")

    def test_same_name_other_size_is_never_a_twin(self):
        self.assertEqual(D.same_file(self.f(name="Movie.mkv", size=900 * MB), self.f(name="Movie.mkv", size=901 * MB)), "")

    def test_same_size_name_a_little_different(self):
        a = self.f(name="Inception.2010.1080p.BluRay.mkv", size=2000 * MB)
        b = self.f(name="Inception 2010 1080p @moviesgroup.mkv", size=2000 * MB)
        self.assertEqual(D.same_file(a, b), "size_fuzzy")

    def test_same_size_missing_or_generic_name(self):
        a = self.f(name="Inception.2010.1080p.mkv", size=2000 * MB)
        self.assertEqual(D.same_file(a, self.f(name="", size=2000 * MB)), "size_fuzzy")
        self.assertEqual(D.same_file(a, self.f(name="video_20240101_123456.mp4", size=2000 * MB)), "size_fuzzy")

    def test_fuzzy_needs_20mb_same_title_episode_and_length(self):
        small = (self.f(name="a b c.mkv", size=5 * MB), self.f(name="a b c d.mkv", size=5 * MB))
        self.assertEqual(D.same_file(*small), "")
        self.assertEqual(D.same_file(self.f(name="x.mkv", size=50 * MB, movie_id=1), self.f(name="", size=50 * MB, movie_id=2)), "")
        self.assertEqual(D.same_file(self.f(name="S01E01.mkv", size=50 * MB, season=1, episode=1),
                                     self.f(name="", size=50 * MB, season=1, episode=2)), "")
        self.assertEqual(D.same_file(self.f(name="x.mkv", size=50 * MB, duration=100), self.f(name="", size=50 * MB, duration=110)), "")
        self.assertEqual(D.same_file(self.f(name="x.mkv", size=50 * MB, duration=100), self.f(name="", size=50 * MB, duration=101)),
                         "size_fuzzy")

    def test_different_names_same_size_are_not_twins(self):
        a = self.f(name="The Matrix 1999 1080p.mkv", size=2000 * MB)
        b = self.f(name="Totally Other Film 2004.mkv", size=2000 * MB)
        self.assertEqual(D.same_file(a, b), "")

    def test_keeper_is_the_fuller_name_then_the_first(self):
        full = self.f(name="Inception.2010.1080p.BluRay.mkv", size=1, msg_id=20)
        bare = self.f(name="video.mp4", size=1, msg_id=10)
        self.assertIs(D.pick_keeper([bare, full]), full)
        a, b = self.f(name="Same Name.mkv", msg_id=30), self.f(name="Same Name.mkv", msg_id=12)
        self.assertIs(D.pick_keeper([a, b]), b)

    def test_noise_words_only_as_words(self):
        self.assertEqual(D.norm_name("Baby.Driver.2017.mkv"), "baby driver 2017")
        self.assertEqual(D.norm_name("Film uploaded by someone.mkv"), "film someone")

    def test_real_quality_from_pixels(self):
        self.assertEqual(D.quality_from_dims(1920, 800), "1080p")           # a wide movie is still 1080p
        self.assertEqual(D.quality_from_dims(1280, 720), "720p")
        self.assertEqual(D.quality_from_dims(3840, 1600), "4K")
        self.assertEqual(D.quality_from_dims(1080, 1920), "1080p")          # portrait
        self.assertEqual(D.quality_from_dims(0, 0), "")


# ================================================================================================ captions
class CaptionTests(unittest.TestCase):
    def test_only_the_link_goes(self):
        self.assertEqual(strip_links("Inception (2010) https://t.me/x/1"), "Inception (2010)")
        self.assertEqual(strip_links("Inception\n👉 t.me/joinchat/abc\n1080p"), "Inception\n1080p")
        self.assertEqual(strip_links("Inception @moviesgroup 1080p"), "Inception 1080p")
        self.assertEqual(strip_links("mail me: a@b.com"), "mail me: a@b.com")             # an e-mail stays
        self.assertEqual(strip_links("Film (www.site.com)"), "Film")

    def test_hidden_link_is_found_and_becomes_plain_text(self):
        self.assertTrue(has_links("Inception 2010", [{"type": "text_link", "url": "https://x"}]))
        self.assertFalse(has_links("Inception 2010", [{"type": "bold"}]))
        self.assertEqual(clean_for_send("⟦gm:-100:5⟧\nInception https://x.y", "f.mkv"), "Inception")
        self.assertEqual(clean_for_send("https://only.link", "Inception.mkv"), "Inception.mkv")

    def test_library_copy_sends_the_clean_caption(self):
        from app import files
        hub = make_hub()
        tg = TG()
        fid = hub.db.x("INSERT INTO files(file_unique_id,file_id,name,caption,size,mime,kind,chat_id,message_id,added) "
                       "VALUES('u','f','Film.mkv','Film 2010 https://t.me/c/1',1,'video/x','video',5,9,1)")
        run(files.send_file(tg, hub.db, fid, 42))
        m, p = tg.calls[-1]
        self.assertEqual((m, p["caption"]), ("copyMessage", "Film 2010"))

    def test_bridge_caption_without_links(self):
        hub = make_hub()
        tgu = hub.tguser
        sent = []

        class C:
            async def get_messages(self, ent, ids=None):
                return SimpleNamespace(media=object(), message="Film 2010\nhttps://t.me/abc")

            async def send_file(self, peer, media, caption=""):
                sent.append(caption)
                return SimpleNamespace(id=3)
        tgu.client = mock.AsyncMock(return_value=C())
        tgu.peer = mock.AsyncMock(return_value="E")
        tgu._bot_peer = mock.AsyncMock(return_value="BOT")
        run(tgu.bridge(-100, 5, "⟦gm:-100:5⟧"))
        self.assertEqual(sent, ["⟦gm:-100:5⟧\nFilm 2010"])


# ================================================================================================ duplicates in the targets
class DedupeTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.hub.tg = TG2()
        self.db, self.tg, self.vp, self.dd = self.hub.db, self.hub.tg, self.hub.vault_posts, self.hub.dedupe
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})

    def copies(self, chat=-1009):
        return [p for m, p in self.tg.calls if m in ("copyMessage", "copyMessages") and p["chat_id"] == chat]

    def test_a_twin_is_never_sent(self):
        mid = bare_title(self.db, "Inception")
        a = source(self.db, mid, "Inception.2010.1080p.BluRay.mkv", 2000 * MB)
        b = source(self.db, mid, "Inception.2010.1080p.BluRay.mkv", 2000 * MB)          # same name, same size
        c = source(self.db, mid, "video.mp4", 2000 * MB)                                 # same size, generic name
        d = source(self.db, mid, "Inception.2010.720p.mkv", 900 * MB)                    # another copy: sent
        run(self.vp.place_title("v", mid))
        placed = {r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")}
        self.assertEqual(placed, {a, d})
        twins = {r["source_id"]: r["reason"] for r in self.db.q("SELECT * FROM vp_twins WHERE tkey='v'")}
        self.assertEqual(twins, {b: "name_size", c: "size_fuzzy"})
        self.assertEqual(len(self.copies()), 2)
        n = len(self.tg.calls)
        self.assertEqual(run(self.vp.place_title("v", mid)), 0)                          # nothing again, ever
        self.assertFalse([m for m, _p in self.tg.calls[n:] if m.startswith("copy")])
        self.assertEqual(self.hub.vault_copy.waiting()["titles"], 0)                      # twins count as placed
        self.assertTrue(self.db.one("SELECT 1 FROM movie_sources WHERE id=?", (b,)))     # still a backup source

    def test_twin_of_a_file_already_there(self):
        mid = bare_title(self.db, "Heat")
        a = source(self.db, mid, "Heat.1995.mkv", 3000 * MB, doc=77)
        run(self.vp.place_title("v", mid))
        b = source(self.db, mid, "Heat 1995 @grp.mkv", 3100 * MB, doc=77)               # the same document, re-posted
        run(self.vp.place_title("v", mid))
        self.assertEqual({r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")}, {a})
        self.assertEqual(self.db.one("SELECT reason FROM vp_twins WHERE source_id=?", (b,))["reason"], "doc")

    def place_raw(self, mid, sids):
        """As 2.39 did: every source sent (the twins too)."""
        with mock.patch.object(self.dd, "on", return_value=False):
            run(self.vp.place_title("v", mid))
        self.assertEqual({r["source_id"] for r in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")}, set(sids))

    def test_sweep_deletes_old_twins_keeps_the_fuller_name_and_logs(self):
        mid = bare_title(self.db, "Show", "series")
        full = source(self.db, mid, "Show.S01E01.1080p.mkv", 1500 * MB, season=1, episode=1)
        bare = source(self.db, mid, "1.mp4", 1500 * MB, season=1, episode=1)
        other = source(self.db, mid, "Show.S01E02.1080p.mkv", 1500 * MB, season=1, episode=2)     # same size, another episode
        self.place_raw(mid, [full, bare, other])
        bare_msg = self.db.one("SELECT msg_id FROM vp_files WHERE source_id=?", (bare,))["msg_id"]
        t = self.vp.target("v")
        r = run(self.dd.sweep_round(t))
        self.assertEqual(r["deleted"], 1)
        dels = [p for m, p in self.tg.calls if m == "deleteMessages"]
        self.assertEqual(dels, [{"chat_id": -1009, "message_ids": [bare_msg]}])         # only the target, never a source
        self.assertEqual({x["source_id"] for x in self.db.q("SELECT source_id FROM vp_files WHERE tkey='v'")}, {full, other})
        log = self.db.one("SELECT * FROM dd_log")
        self.assertEqual((log["source_id"], log["reason"]), (bare, "size_fuzzy"))
        self.assertIn("1.mp4", self.dd.log_text())
        self.assertTrue(any(m == "editMessageText" or m == "editMessageCaption" for m, _p in self.tg.calls))   # the post again
        r2 = run(self.dd.sweep_round(t))                                                 # the end: nothing more
        self.assertTrue(r2["end"])
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM dd_log")["c"], 1)

    def test_sweep_goes_on_from_where_it_stopped(self):
        t = self.vp.target("v")
        mids = []
        for i in range(3):
            mid = bare_title(self.db, f"T{i}")
            s1 = source(self.db, mid, f"T{i}.mkv", 100 * MB)
            s2 = source(self.db, mid, f"T{i}.mkv", 100 * MB)
            self.place_raw_many(mid, [s1, s2])
            mids.append(mid)
        r = run(self.dd.sweep_round(t, n_posts=1))
        self.assertEqual((r["posts"], r["deleted"]), (1, 1))
        dd2 = type(self.dd)(self.hub)                                                     # a restart / an update
        r = run(dd2.sweep_round(t, n_posts=5))
        self.assertEqual((r["posts"], r["deleted"]), (2, 2))

    def place_raw_many(self, mid, sids):
        with mock.patch.object(self.dd, "on", return_value=False):
            run(self.vp.place_title("v", mid))

    def test_bot_refused_the_account_deletes(self):
        mid = bare_title(self.db, "Old")
        s1 = source(self.db, mid, "Old.mkv", 100 * MB)
        s2 = source(self.db, mid, "Old.mkv", 100 * MB)
        self.place_raw_many(mid, [s1, s2])
        self.tg.fail.add("deleteMessages")
        acct = FakeAccount()
        acct.messages = {r["msg_id"]: SimpleNamespace(id=r["msg_id"], media=object(), message="", entities=[], sender_id=1, out=False)
                         for r in self.db.q("SELECT msg_id FROM vp_files")}
        self.hub.tguser = acct
        r = run(self.dd.sweep_round(self.vp.target("v")))
        self.assertEqual(r["deleted"], 1)
        self.assertEqual(acct.deleted[0][0], "ENT-1009")

    def test_the_last_copy_is_never_deleted(self):
        mid = bare_title(self.db, "Gone")
        s1 = source(self.db, mid, "Gone.2001.1080p.mkv", 100 * MB)
        s2 = source(self.db, mid, "Gone.2001.1080p.mkv", 100 * MB)
        self.place_raw_many(mid, [s1, s2])
        acct = FakeAccount()
        m2 = self.db.one("SELECT msg_id FROM vp_files WHERE source_id=?", (s2,))["msg_id"]
        acct.messages = {m2: SimpleNamespace(id=m2, media=object(), message="", entities=[], sender_id=1, out=False)}   # s1 is gone
        self.hub.tguser = acct
        r = run(self.dd.sweep_round(self.vp.target("v")))
        self.assertEqual(r["deleted"], 0)
        self.assertFalse([p for m, p in self.tg.calls if m == "deleteMessages"])

    def test_captions_with_links_fixed_from_the_database(self):
        mid = bare_title(self.db, "Linked")
        s1 = source(self.db, mid, "Linked.2010 t.me/grp.mkv", 100 * MB)
        with mock.patch.object(features, "on", side_effect=lambda k: False if k == "caption_links_clean" else _real_on(k)):
            run(self.vp.place_title("v", mid))
        r = run(self.dd.sweep_round(self.vp.target("v")))
        self.assertEqual(r["captions"], 1)
        fmsg = self.db.one("SELECT msg_id FROM vp_files WHERE source_id=?", (s1,))["msg_id"]
        caps = [p["caption"] for m, p in self.tg.calls if m == "editMessageCaption" and p.get("message_id") == fmsg]
        self.assertEqual(len(caps), 1)
        self.assertNotIn("t.me", caps[0])
        self.assertIn("Linked.2010", caps[0])
        _ = s1

    def test_new_file_caption_has_no_link_and_the_real_quality(self):
        mid = bare_title(self.db, "Q")
        source(self.db, mid, "Q.2010.720p https://x.y/z.mkv", 900 * MB, quality="720p", width=1920, height=1080)
        run(self.vp.place_title("v", mid))
        cap = self.copies()[0]["caption"]
        self.assertIn("1080p", cap)                    # the pixels, not the name
        self.assertNotIn("https", cap)

    def test_screen_and_report(self):
        text, kb = self.dd.screen()
        self.assertIn("🧹", text)
        self.assertEqual(kb["inline_keyboard"][0][0]["callback_data"], "dd:log")


_real_on = features.on


# ================================================================================================ speed, parallel, batches
class SpeedTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.hub.tg = TG2()
        self.db, self.tg, self.vp, self.sp = self.hub.db, self.hub.tg, self.hub.vault_posts, self.hub.speed
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})

    def test_presets(self):
        self.assertEqual(self.sp.preset(), "fast")                                        # the default
        self.assertTrue(self.sp.parallel_targets() and self.sp.batch_copy())
        self.sp.set_preset("slow")
        self.assertFalse(self.sp.parallel_targets() or self.sp.batch_copy())
        self.sp.set_preset("max")
        self.assertFalse(self.sp.bulk_forward_ok())                                      # no scanning account
        self.assertEqual(self.sp.split_ranges(), 4)

    def test_peer_flood_stops_everything(self):
        from app.tguser.governor import Governor
        gov = self.hub.governor
        self.assertIsInstance(gov, Governor)
        self.sp.set_preset("max")

        class PeerFloodError(Exception):
            pass

        class Req:
            pass

        class Client:
            async def _call(self, sender, request):
                raise PeerFloodError("PEER_FLOOD")
        c = Client()
        gov.wrap(c)
        self.hub.notify_admins = mock.AsyncMock()
        with self.assertRaises(PeerFloodError):
            run(c._call(None, Req()))
        self.assertTrue(self.sp.halted())
        self.assertEqual(self.sp.preset(), "slow")
        self.hub.notify_admins.assert_awaited()
        self.sp.set_preset("max")
        self.assertEqual(self.sp.preset(), "fast")                                        # 🚀 stays off for 24 hours
        self.assertTrue(is_restricted(PeerFloodError("x")))
        self.assertFalse(is_restricted(RuntimeError("x")))

    def test_each_target_its_own_runner(self):
        """Two targets: their sends overlap in time (2.39 sent one target after the other)."""
        log = []

        async def slow_call(method, **p):
            if method.startswith("copy"):
                log.append(("start", p["chat_id"], time.monotonic()))
                await asyncio.sleep(0.05)
                log.append(("end", p["chat_id"], time.monotonic()))
            return await TG2.call(self.tg, method, **p)
        t1, t2 = {"key": "v", "chat_id": -1009}, {"key": "m-3003", "chat_id": -3003}
        mids = [add_title(self.db, f"P{i}")[0] for i in range(2)]
        for mid in mids:
            for k in ("v", "m-3003"):
                self.db.x("INSERT OR REPLACE INTO vp_queue(tkey,movie_id,prio,added,pos) VALUES(?,?,1,?,0)", (k, mid, time.time()))

        async def fake_place(tkey, mid, bridge=False):
            await self.vp.send(-1009 if tkey == "v" else -3003, "copyMessage", from_chat_id=5, message_id=mid)
            return 1
        self.tg.call = slow_call
        with mock.patch.object(self.vp, "place_title", side_effect=fake_place):
            t0 = time.monotonic()
            r = run(self.vp.run_queue(limit=10))
            took = time.monotonic() - t0
        self.assertEqual(r["titles"], 4)
        self.assertLess(took, 0.19)                                                       # 4 × 0.05 one after another
        _ = (t1, t2)

    def test_slow_preset_is_one_runner(self):
        self.sp.set_preset("slow")
        self.assertFalse(self.vp.parallel())

    def test_pace_of_one_chat_does_not_hold_another(self):
        with mock.patch.object(V, "SEND_GAP", 0.3):
            async def go():
                await self.vp._pace(-5)
                t0 = time.monotonic()
                await self.vp._pace(-6)                                                   # another chat: at once
                return time.monotonic() - t0
            self.assertLess(run(go()), 0.1)

    def test_a_429_slows_that_chat_only(self):
        self.vp._gap_flood(-5, 30)
        self.assertGreater(self.vp.gap(-5), V.SEND_GAP)
        self.assertEqual(self.vp.gap(-6), V.SEND_GAP)
        for _ in range(40 * 10):
            self.vp._gap_ok(-5)
        self.assertEqual(self.vp.gap(-5), V.SEND_GAP)

    def test_batch_into_a_topic_from_the_storage_group(self):
        """A genre group with topics: the copies from the storage group go 100 at a time WITH message_thread_id."""
        mid, sids = add_title(self.db, "Series", "series", ((1, 1), (1, 2), (1, 3)))
        run(self.vp.place_title("v", mid))
        t = {"key": "mX", "chat_id": -4004, "layout": "group", "topics": True}
        with mock.patch.object(self.vp, "target", side_effect=lambda k: t if k == "mX" else type(self.vp).target(self.vp, k)), \
                mock.patch.object(self.vp, "thread_for", return_value=77, create=True):
            post = {"post_id": 500, "thread": 77}
            todo = self.vp.sources([mid])
            run_ = self.vp._batch_run(t, todo, 0, mid, [self.db.one("SELECT * FROM movies WHERE id=?", (mid,))], "series",
                                      self.vp.label_of(mid, 0, todo[0], "series"))
            got = run(self.vp._copy_batch(t, run_, 77, [dict(self.db.one("SELECT * FROM movies WHERE id=?", (mid,)))]))
        self.assertEqual(len(got), len(run_))
        batch = [p for m, p in self.tg.calls if m == "copyMessages"]
        self.assertEqual(batch[-1]["message_thread_id"], 77)
        self.assertEqual(batch[-1]["from_chat_id"], -1009)
        self.assertNotIn("remove_caption", batch[-1])                                     # the storage group's captions stay
        _ = (post, sids)

    def test_a_batch_telegram_cut_short_is_taken_back(self):
        mid, _ = add_title(self.db, "Cut", "series", ((1, 1), (1, 2)))
        run(self.vp.place_title("v", mid))
        t = {"key": "mY", "chat_id": -4005, "layout": "group"}
        todo = self.vp.sources([mid])
        mem = [dict(self.db.one("SELECT * FROM movies WHERE id=?", (mid,)))]
        r_ = self.vp._batch_run(t, todo, 0, mid, mem, "series", self.vp.label_of(mid, 0, todo[0], "series"))
        self.tg.skip_one = True
        self.assertIsNone(run(self.vp._copy_batch(t, r_, 0, mem)))
        self.assertTrue([p for m, p in self.tg.calls if m == "deleteMessages" and p["chat_id"] == -4005])


# ================================================================================================ 🚀 the scanning account
class BulkForwardTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.hub.tg = TG2()
        self.db, self.vp, self.vc, self.sp = self.hub.db, self.hub.vault_posts, self.hub.vault_copy, self.hub.speed
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})
        self.acct = FakeAccount(uid=555)
        self.hub.g2.scan_user = self.acct
        self.db.meta_set("feat:scan_account", json.dumps({"on": True}))
        self.sp.set_preset("max")
        self.sp.db.meta_set("speed:ramp", json.dumps({"batch": 20, "pause": 0, "ok": 0}))
        self.vc._forward_request = staticmethod(lambda **kw: SimpleNamespace(**kw))

    def test_forward_batch_records_and_queues_captions_for_the_account(self):
        def answer(req):
            ups = []
            for i, r in enumerate(req.random_id):
                u = type("UpdateMessageID", (), {})()
                u.random_id, u.id = r, 9000 + i
                ups.append(u)
            return SimpleNamespace(updates=ups)
        self.acct.answer = answer
        with mock.patch.object(features, "on", side_effect=lambda k: True if k in ("scan_account", "vault_bulk_forward") else _real_on(k)):
            self.assertTrue(self.sp.bulk_forward_ok())
            mid = bare_title(self.db, "Fwd", "series")
            for e in (1, 2, 3):
                source(self.db, mid, f"Fwd.S01E0{e}.mkv", (500 + e) * MB, season=1, episode=e, file_row=False, msg=100 + e)
            n = run(self.vp.place_title("v", mid, bridge=True))
        self.assertEqual(n, 3)
        req = self.acct.requests[-1]
        self.assertEqual((req.id, req.drop_author, req.drop_media_captions), ([101, 102, 103], True, True))
        self.assertEqual(req.top_msg_id, self.hub.vault.topic("series"))
        self.assertEqual(sorted(r["msg_id"] for r in self.db.q("SELECT msg_id FROM vp_files WHERE tkey='v'")), [9000, 9001, 9002])
        caps = self.db.q("SELECT * FROM vp_capfix")
        self.assertEqual({r["by_acct"] for r in caps}, {"scan"})
        run(self.hub.dedupe.run_capfix())
        self.assertEqual(len(self.acct.edited), 3)                                        # the account writes them
        self.assertFalse(self.db.q("SELECT * FROM vp_capfix"))

    def test_flood_shrinks_the_ramp_and_files_go_the_usual_way(self):
        class FloodWaitError(Exception):
            seconds = 40

        def answer(req):
            raise FloodWaitError("A wait of 40 seconds is required")
        self.acct.answer = answer
        self.sp.db.meta_set("speed:ramp", json.dumps({"batch": 60, "pause": 0, "ok": 0}))
        t = self.vp.target("v")
        run_ = [{"id": 1, "chat_id": -1001, "msg_id": 5}]
        with mock.patch("asyncio.sleep", new=mock.AsyncMock()):
            self.assertIsNone(run(self.vc.forward_run(t, run_, 10, ["c"])))
        self.assertEqual(self.sp.ramp()["batch"], 30)

    def test_never_the_personal_account(self):
        self.hub.g2.scan_user = SimpleNamespace(configured=lambda: False)
        with mock.patch.object(features, "on", side_effect=lambda k: True if k == "scan_account" else _real_on(k)):
            self.assertFalse(self.sp.bulk_forward_ok())

    def test_ramp_goes_up_while_quiet(self):
        for _ in range(6):
            self.sp.ramp_ok()
        self.assertEqual(self.sp.ramp()["batch"], 60)


class CeilingTests(Fast, unittest.TestCase):
    """2.40.2: the screenshot - "today 1,191 of 150" and then nothing moved: the library copies were counted too."""

    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.hub.tg = TG2()
        self.db, self.vc = self.hub.db, self.hub.vault_copy
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})

    def test_over_the_ceiling_the_library_still_moves_and_the_admin_is_told(self):
        self.db.meta_set(f"vcopy:{self.vc._day()}", "1191")                  # as in the screenshot
        self.hub.tguser.configured = lambda: True
        self.hub.movies.bridge_row = mock.AsyncMock(side_effect=AssertionError("no account sends over the ceiling"))
        for i in range(30):                                                    # far past the first 2000? the query finds them
            add_title(self.db, f"NoLib{i}", file_row=False)
        lib, _ = add_title(self.db, "Lib")
        got = run(self.vc.round())
        self.assertEqual(got, 1)
        self.assertEqual({r["movie_id"] for r in self.db.q("SELECT movie_id FROM vp_files")}, {lib})
        news = [p["text"] for m, p in self.hub.tg.calls if m == "sendMessage" and "תקרה" in p.get("text", "")]
        self.assertTrue(news and "כשמתחיל יום חדש בשרת" in news[0])
        self.assertIn("דרך החשבון האישי היום: 1,191 מתוך", self.vc.status_text())

    def test_fast_rounds_follow_each_other(self):
        self.hub.speed.set_preset("fast")
        self.assertEqual(self.vc.rest(5), 5.0)
        self.assertGreater(self.vc.rest(0), 30)
        self.hub.speed.set_preset("slow")
        self.assertGreater(self.vc.rest(5), 30)


# ================================================================================================ going on after an update
class ResumeTests(Fast, unittest.TestCase):
    def test_update_in_the_middle_of_a_transfer(self):
        from app.ai.router import AIRouter
        from app.config import Settings
        from app.db import DB
        from app.hub import Hub
        from app.jobs import Jobs
        from tests.test_features import FakeClient, ok
        path = os.path.join(tempfile.mkdtemp(), "hub.db")

        def new_hub():
            s = Settings(bot_token="1:T", admin_ids={1}, allowed_ids={2}, secret_key="k", tg_api_id=1, tg_api_hash="h")
            hub = Hub(s, DB(path), TG2(), AIRouter(DB(path), "k", FakeClient([("groq", [ok()])]), 5))
            hub.jobs = Jobs(hub)
            hub.vault._save({"chat_id": -1009, "title": "מחסן", "topics": {k: i + 10 for i, (k, _n, _c) in enumerate(V.TOPICS)},
                             "control": 0})
            hub.stickers.ensure = mock.AsyncMock(return_value={})
            return hub
        hub = new_hub()
        mids = [add_title(hub.db, f"R{i}")[0] for i in range(3)]
        for mid in mids:
            hub.db.x("INSERT OR REPLACE INTO vp_queue(tkey,movie_id,prio,added,pos) VALUES('v',?,1,?,0)", (mid, time.time()))
        run(hub.vault_posts.run_queue(limit=1))                                           # one title, then "the update"
        hub.vault_copy._use(1)
        hub.db.meta_set("media_scan:-1001:pv", "4242")
        hub.db.meta_set("dd:sweep:v", "17")
        sent_before = {r["source_id"] for r in hub.db.q("SELECT source_id FROM vp_files")}
        hub.db.conn.commit()
        hub2 = new_hub()                                                                  # the new version starts
        self.assertEqual(hub2.db.one("SELECT COUNT(*) c FROM vp_queue")["c"], 2)
        self.assertEqual({r["source_id"] for r in hub2.db.q("SELECT source_id FROM vp_files")}, sent_before)
        self.assertEqual(hub2.vault_copy.used_today(), 1)
        self.assertEqual(hub2.db.meta_get("media_scan:-1001:pv"), "4242")
        self.assertEqual(hub2.db.meta_get("dd:sweep:v"), "17")
        n0 = len([1 for m, _p in hub2.tg.calls if m.startswith("copy")])
        run(hub2.vault_posts.run_queue(limit=10))
        copies = [p for m, p in hub2.tg.calls[n0:] if m.startswith("copy")]
        self.assertEqual(len(copies), 2)                                                  # only what was left
        self.assertEqual(hub2.db.one("SELECT COUNT(*) c FROM vp_files")["c"], 3)


# ================================================================================================ the full scan
def msg(i, media=True):
    import datetime
    return SimpleNamespace(id=i, date=datetime.datetime(2024, 1, 1), message="", text="", sender_id=1, sender=None,
                           reply_to_msg_id=None, action=None, photo=None, voice=None, media=object() if media else None,
                           document=None, video=None, audio=None, file=None, grouped_id=None, reply_to=None, fwd_from=None,
                           post_author=None, entities=None)


class ScanTests(unittest.TestCase):
    def setUp(self):
        # the server has Telethon: its real filters would make two marks (pv, doc). The fake clients here read
        # one list, so the scan uses the single mark ("all") as it does without Telethon
        p = mock.patch.dict(sys.modules, {"telethon.tl.types": None})
        p.start()
        self.addCleanup(p.stop)

    def client(self, n, state):
        class C:
            async def get_messages(self, ent, limit=None, ids=None):
                return [msg(n)]

            def iter_messages(self, ent, filter=None, min_id=0, max_id=0, reverse=False, wait_time=None, limit=None):
                state["calls"].append((min_id, max_id))

                async def gen():
                    hi = (max_id - 1) if max_id else n
                    for i in range(min_id + 1, hi + 1):
                        if state.get("crash") == i:
                            state["crash"] = None
                            raise RuntimeError("crash")
                        yield msg(i)
                return gen()
        return C()

    def scan(self, hub, c, **kw):
        tgu = hub.tguser
        tgu.client = mock.AsyncMock(return_value=c)
        tgu.peer = mock.AsyncMock(return_value="E")
        return run(tgu.scan_media(-1001, sleep=mock.AsyncMock(), **kw))

    def test_ranges_each_with_its_own_place_and_resume(self):
        hub = make_hub()
        state = {"calls": [], "crash": 20500}
        n = 40000
        with mock.patch.object(type(hub.tguser), "SPLIT_MIN", 1000):
            with self.assertRaises(Exception):
                self.scan(hub, self.client(n, state), split=4)
            plan = json.loads(hub.db.meta_get("media_scan_plan:-1001:all"))
            self.assertEqual(len(plan["ranges"]), 4)
            self.assertEqual(int(hub.db.meta_get("media_scan:-1001:all") or 0), 0)       # the main mark waits for all
            r1 = int(hub.db.meta_get("media_scan:-1001:all:r2") or 0)
            self.assertGreater(r1, 20000)                                                  # that range saved its place
            state["calls"].clear()
            self.scan(hub, self.client(n, state), split=4)
        self.assertEqual(hub.db.meta_get("media_scan:-1001:all"), str(n))
        self.assertEqual(hub.db.meta_get("media_scan_plan:-1001:all"), "")
        starts = sorted(c[0] for c in state["calls"])
        self.assertIn(r1, starts)                                                          # range 2 went on from its place

    def test_takeout_delay_falls_back_at_once(self):
        hub = make_hub()
        state = {"calls": []}
        c = self.client(50, state)

        class TakeoutInitDelayError(Exception):
            seconds = 3600

        class Ctx:
            async def __aenter__(s):
                raise TakeoutInitDelayError("wait")

            async def __aexit__(s, *a):
                return False
        c.takeout = lambda **kw: Ctx()
        self.scan(hub, c, takeout=True)
        self.assertEqual(hub.db.meta_get("media_scan:-1001:all"), "50")
        self.assertGreater(float(hub.db.meta_get("takeout:delay_until")), time.time())

    def test_takeout_used_when_allowed(self):
        hub = make_hub()
        state = {"calls": []}
        c = self.client(30, state)
        used = []

        class Ctx:
            async def __aenter__(s):
                used.append(1)
                return c

            async def __aexit__(s, *a):
                return False
        c.takeout = lambda **kw: Ctx()
        self.scan(hub, c, takeout=True)
        self.assertEqual(used, [1])
        self.assertEqual(hub.db.meta_get("media_scan:-1001:all"), "30")

    def test_with_telethon_filters_both_marks_reach_the_end(self):
        """As on the server (Telethon installed): two filters, two marks, with ranges and takeout."""
        import types
        fake = types.ModuleType("telethon.tl.types")
        fake.InputMessagesFilterDocument = type("InputMessagesFilterDocument", (), {})
        fake.InputMessagesFilterPhotoVideo = type("InputMessagesFilterPhotoVideo", (), {})
        hub = make_hub()
        state = {"calls": []}
        c = self.client(30000, state)

        class Ctx:
            async def __aenter__(s):
                return c

            async def __aexit__(s, *a):
                return False
        c.takeout = lambda **kw: Ctx()
        with mock.patch.dict(sys.modules, {"telethon.tl.types": fake}), \
                mock.patch.object(type(hub.tguser), "SPLIT_MIN", 1000):
            self.scan(hub, c, split=2, takeout=True)
        self.assertEqual(hub.db.meta_get("media_scan:-1001:pv"), "30000")
        self.assertEqual(hub.db.meta_get("media_scan:-1001:doc"), "30000")
        self.assertEqual(hub.db.meta_get("media_scan_plan:-1001:pv"), "")

    def test_speed_decides_groups_at_once(self):
        hub = make_hub()
        hub.speed.set_preset("max")
        self.assertEqual(hub.speed.scan_parallel(4), 6)
        hub.speed.set_preset("slow")
        self.assertEqual(hub.speed.scan_parallel(4), 2)

    def test_one_screen_with_speed_and_live_lines(self):
        from tests.test_v234 import TG as TG_
        hub = make_hub()
        hub.tg = TG_()
        from app.tguser import store as tgstore
        tgstore.upsert_group(hub.db, -1001, "קבוצה", "")
        hub.db.meta_set("scan_pos:-1001", json.dumps({"top": 500, "newest": 1000, "top0": 0, "t0": time.time() - 60, "at": time.time(),
                                                      "rate": 12, "how": "filters"}))
        run(hub.scan_select.screen(1))
        text = hub.tg.sent[-1][1]
        kb = hub.tg.sent[-1][2]["reply_markup"]["inline_keyboard"]
        self.assertIn("🔍 סריקה מלאה", text)
        self.assertIn("50%", text)
        datas = [b["callback_data"] for row in kb for b in row]
        self.assertIn("ss:sp:max:0", datas)
        self.assertIn("ss:to:0", datas)


# ================================================================================================ adult tags
class AdultTagTests(unittest.TestCase):
    def hub(self, keywords):
        from tests.test_v239 import tmdb_hub
        tm = MockTMDB()
        tm.keywords = keywords
        return tmdb_hub(tm), tm

    def test_case_hyphen_space_resolve_by_itself_near_needs_a_choice(self):
        hub, _ = self.hub({"hand job": [{"id": 11, "name": "Hand-Job"}], "cheerleader": [{"id": 12, "name": "cheerleaders"},
                                                                                           {"id": 13, "name": "cheer"}]})
        ad = hub.adult
        r = run(ad.resolve_keywords(seed={"x": ["hand job", "cheerleader"]}))
        self.assertEqual(r["resolved"], 1)
        names = [m["name"] for m in ad.misses()]
        self.assertEqual(names, ["cheerleader"])
        cands = ad.candidates("cheerleader")
        self.assertEqual(cands[0]["name"], "cheerleaders")                                  # the plural first
        rid = ad.misses()[0]["rid"]
        self.assertEqual(ad.pick_keyword(rid, 12), "cheerleader")
        self.assertFalse(ad.misses())
        self.assertTrue(hub.db.one("SELECT 1 FROM adult_keywords WHERE id=12"))

    def test_resolved_later_leaves_the_list_and_refresh_rebuilds(self):
        hub, tm = self.hub({})
        ad = hub.adult
        run(ad.resolve_keywords(seed={"x": ["foo bar"]}))
        self.assertEqual(len(ad.misses()), 1)
        tm.keywords = {"foo bar": [{"id": 21, "name": "foo bar"}]}
        run(ad.resolve_keywords(seed={"x": ["foo bar"]}))
        self.assertFalse(ad.misses())
        hub.db.x("INSERT INTO adult_keyword_misses(name,tier,at) VALUES('stale','x',1)")
        run(ad.resolve_keywords(seed={"x": ["foo bar"]}, refresh=True))
        self.assertFalse(ad.misses())

    def test_skip(self):
        hub, _ = self.hub({"qq": [{"id": 31, "name": "qqs"}]})
        ad = hub.adult
        run(ad.resolve_keywords(seed={"x": ["qq"]}))
        rid = ad.misses()[0]["rid"]
        self.assertEqual(ad.skip_keyword(rid), "qq")
        run(ad.resolve_keywords(seed={"x": ["qq"]}, refresh=True))
        self.assertFalse(ad.misses())                                                       # never listed again


# ================================================================================================ the switches
class SwitchTests(unittest.TestCase):
    def test_new_switches_on_and_registered(self):
        from app import newdefaults
        for k in newdefaults.V240_NEW:
            self.assertIn(k, features.CATALOG, k)
            self.assertIn(k, features.LIVE, k)
        self.assertEqual(len(newdefaults.V240_NEW), 12)
        for k in newdefaults.V2403_NEW:
            self.assertIn(k, features.LIVE, k)
        self.assertEqual(features.CFG_DEFAULTS["vault_speed"]["preset"], "fast")


if __name__ == "__main__":
    unittest.main()
