"""2.40.4: a lighter server (the waiting count in the database, no group search index, database upkeep), one banner
for every movie request, samples found by their length only, the scan account live, sensitive content on the accounts,
the full scan's live banner, helper bots the main bot hands copies to, and watching in Telegram or in the app's player."""
import asyncio
import os
import sys
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import vault as V  # noqa: E402
from app.movies import watch_mode as W  # noqa: E402
from app.security import decrypt  # noqa: E402
from app.telegram import TGError  # noqa: E402
from app.vault_posts import PostsError  # noqa: E402
from tests.test_v234 import TG, add_title, hub_with_vault  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(c):
    return asyncio.run(c)


class MemberTG(TG):
    """Telegram that also answers getChatMember (who is in which group)."""

    def __init__(self):
        super().__init__()
        self.member: dict[tuple[int, int], str] = {}

    async def call(self, method, **p):
        if method == "getChatMember":
            self.calls.append((method, p))
            return {"status": self.member.get((p["chat_id"], p["user_id"]), "left")}
        return await super().call(method, **p)


class HelperTG:
    def __init__(self, fail=None):
        self.calls, self.n, self.fail = [], 5000, fail

    async def call(self, method, **p):
        self.calls.append((method, p))
        if self.fail:
            raise TGError(method, self.fail[1], self.fail[0])
        if method.startswith("copy"):
            self.n += 1
            return [{"message_id": self.n}] if method == "copyMessages" else {"message_id": self.n}
        return True

    def of(self, method):
        return [p for m, p in self.calls if m == method]


class Base(unittest.TestCase):
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()
        self.addCleanup(self._gap.stop)
        self.hub = hub_with_vault()
        self.db, self.tg, self.vp = self.hub.db, self.hub.tg, self.hub.vault_posts


# ================================================================================================ the waiting count
class WaitingTests(Base):
    def test_counted_in_the_database_and_cached(self):
        vc = self.hub.vault_copy
        m1, s1 = add_title(self.db, "One")
        m2, s2 = add_title(self.db, "Two")
        self.assertEqual(vc.waiting(fresh=True)["titles"], 2)
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('v',?,?,1,-1009,50,?)",
                  (s1[0], m1, time.time()))
        self.assertEqual(vc.waiting()["titles"], 2)                         # kept for 5 minutes
        self.assertEqual(vc.waiting(fresh=True)["titles"], 1)
        self.db.x("INSERT INTO sample_sources(source_id,movie_id,at) VALUES(?,?,?)", (s2[0], m2, time.time()))
        self.assertEqual(vc.waiting(fresh=True)["titles"], 0)               # a sample is not waiting


# ================================================================================================ group search removed
class GroupSearchTests(Base):
    def test_no_index_no_command(self):
        t = self.db.one("SELECT 1 FROM sqlite_master WHERE name='tg_messages_fts'")
        self.assertIsNone(t)
        bot = open(os.path.join(ROOT, "app", "bot.py"), encoding="utf-8").read()
        self.assertNotIn('"/groupsearch"', bot)
        self.assertNotIn("/groupsearch", open(os.path.join(ROOT, "MANUAL_HE.txt"), encoding="utf-8").read())

    def test_wal_limit(self):
        import tempfile

        from app.db import DB
        with tempfile.TemporaryDirectory() as d:
            db = DB(os.path.join(d, "x.db"))
            n = db.conn.execute("PRAGMA journal_size_limit").fetchone()[0]
            db.conn.close()
        self.assertEqual(n, 64 * 2**20)


# ================================================================================================ database upkeep
class UpkeepTests(Base):
    def test_optimize_once_a_day(self):
        pf = self.hub.perf
        with mock.patch.object(pf, "_optimize") as opt:
            self.assertTrue(run(pf.db_upkeep())["optimized"])
            self.assertFalse(run(pf.db_upkeep())["optimized"])
        self.assertEqual(opt.call_count, 1)

    def test_vacuum_only_quiet_hours_and_with_room(self):
        pf = self.hub.perf
        self.hub.s.db_path = "/tmp/x.db"
        self.db.meta_set("slim:first_done", "1")                            # 2.40.5: the cleaning comes first
        self.db.meta_set("placed:first_done", "1")                          # 2.41.0: and the records of placed files
        said = []
        pf._say = mock.AsyncMock(side_effect=lambda t: said.append(t))
        with mock.patch.object(pf, "_optimize"), mock.patch.object(pf, "_vacuum") as vac, \
                mock.patch.object(pf, "_db_size", return_value=2 * 2**30):
            with mock.patch.object(pf, "_quiet_now", return_value=False):
                self.assertFalse(run(pf.db_upkeep())["vacuumed"])           # daytime: never
            with mock.patch.object(pf, "_quiet_now", return_value=True), mock.patch.object(pf, "disk_free", return_value=(1.0, 0.1)):
                self.assertFalse(run(pf.db_upkeep())["vacuumed"])           # 1GB free for a 2GB database: no
            self.assertEqual(vac.call_count, 0)
            self.assertIn("נדחתה", said[-1])
            with mock.patch.object(pf, "_quiet_now", return_value=True), mock.patch.object(pf, "disk_free", return_value=(50.0, 0.8)):
                self.assertTrue(run(pf.db_upkeep())["vacuumed"])
                self.assertFalse(run(pf.db_upkeep())["vacuumed"])           # once
        self.assertEqual(vac.call_count, 1)
        self.assertTrue(any("נדחס" in t for t in said))


# ================================================================================================ the requests banner
class RequestsBannerTests(Base):
    def req(self, uid, q):
        return self.db.x("INSERT INTO movie_requests(user_id,query,ts) VALUES(?,?,?)", (uid, q, time.time()))

    def test_one_banner_that_rings_again(self):
        rb = self.hub.requests_banner
        self.req(5, "Dune 3")
        run(rb.post())
        first = {c: t for c, t, _k in self.tg.sent}
        self.assertTrue(all("Dune 3" in t for t in first.values()))
        self.req(6, "dune   3")                                          # the same title: one line, ×2
        self.req(7, "Matrix 5")
        n0 = len(self.tg.sent)
        run(rb.post())
        new = self.tg.sent[n0:]
        self.assertEqual(len(new), len(self.hub.s.admin_ids))              # sent again (rings) to every admin
        self.assertIn("×2", new[0][1])
        self.assertIn("Matrix 5", new[0][1])
        self.assertEqual(len(self.tg.of("deleteMessage")), len(self.hub.s.admin_ids))   # the old one is gone

    def test_ok_closes_every_same_request_and_tells_them(self):
        rb = self.hub.requests_banner
        r1 = self.req(5, "Dune 3")
        self.req(6, "Dune 3")
        run(rb.post())
        n0 = len(self.tg.sent)
        run(rb.callback(1, 1, f"rq:ok:{r1}:0", "cb"))
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM movie_requests WHERE status='open'")["c"], 0)
        told = {c for c, _t, _k in self.tg.sent[n0:]}
        self.assertTrue({5, 6} <= told)
        self.assertTrue(self.tg.of("editMessageText"))                       # refreshed, not sent again

    def test_not_for_users(self):
        r1 = self.req(5, "Dune 3")
        run(self.hub.requests_banner.callback(5, 5, f"rq:no:{r1}:0", "cb"))
        self.assertEqual(self.db.one("SELECT status FROM movie_requests WHERE id=?", (r1,))["status"], "open")

    def test_pages(self):
        rb = self.hub.requests_banner
        for i in range(23):
            self.req(5, f"Title {i}")
        text, kb = rb.render(0)
        self.assertIn("עמוד 1 מתוך 3", text)
        self.assertEqual(kb["inline_keyboard"][-1][0]["callback_data"], "rq:p:1")


# ================================================================================================ samples by length
class SampleTests(Base):
    def movie(self, title, kind="movie", runtime=120, durs=(7200, 300)):
        mid, sids = add_title(self.db, title, kind, tuple((1 if kind == "series" else 0, i + 1 if kind == "series" else 0)
                                                          for i in range(len(durs))))
        self.db.x("UPDATE movies SET runtime=? WHERE id=?", (runtime, mid))
        for sid, d in zip(sids, durs):
            self.db.x("UPDATE movie_sources SET duration=? WHERE id=?", (d, sid))
        return mid, sids

    def test_short_cut_of_a_movie_with_a_full_copy(self):
        mid, sids = self.movie("Film")
        self.assertEqual(self.hub.dedupe.samples_among([mid]), {sids[1]})

    def test_never_without_a_full_copy_or_length(self):
        dd = self.hub.dedupe
        mid, _ = self.movie("Parts", durs=(2400, 300))                       # no copy near the full length
        self.assertEqual(dd.samples_among([mid]), set())
        mid2, _ = self.movie("NoLen", runtime=0)
        self.assertEqual(dd.samples_among([mid2]), set())
        mid3, _ = self.movie("Show", kind="series", durs=(2400, 300))        # a 5-minute episode is an episode
        self.assertEqual(dd.samples_among([mid3]), set())

    def test_never_by_name(self):
        mid, sids = add_title(self.db, "Trailer Park", "movie", ((0, 0), (0, 0)))
        self.db.x("UPDATE movies SET runtime=100 WHERE id=?", (mid,))
        self.db.x("UPDATE movie_sources SET duration=6000, name='Trailer.Park.SAMPLE.trailer.mkv' WHERE movie_id=?", (mid,))
        self.assertEqual(self.hub.dedupe.samples_among([mid]), set())

    def test_sweep_deletes_only_with_the_full_copy_there(self):
        dd = self.hub.dedupe
        t = self.vp.target("v")
        mid, sids = self.movie("Film")
        for i, sid in enumerate(sids):
            self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('v',?,?,7,-1009,?,?)",
                      (sid, mid, 100 + i, time.time()))
        dd._refresh_post = mock.AsyncMock()
        self.assertEqual(run(dd._drop_samples(t, 7)), 1)
        self.assertEqual(self.tg.of("deleteMessages")[0]["message_ids"], [101])
        self.assertEqual(self.db.one("SELECT reason FROM dd_log")["reason"], "sample")

    def test_sweep_keeps_the_sample_when_the_full_copy_is_elsewhere(self):
        dd = self.hub.dedupe
        t = self.vp.target("v")
        mid, sids = self.movie("Film", durs=(7200, 300, 2400))
        for i, sid in enumerate(sids[1:]):                                   # the sample and a part, no full copy here
            self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,added) VALUES('v',?,?,7,-1009,?,?)",
                      (sid, mid, 100 + i, time.time()))
        self.assertEqual(run(dd._drop_samples(t, 7)), 0)
        self.assertFalse(self.tg.of("deleteMessages"))


# ================================================================================================ the accounts
class AccountTests(Base):
    def fake_telethon(self, enabled=False, can=True):
        sent = []

        class Get:
            pass

        class Set:
            def __init__(self, sensitive_enabled):
                sent.append(sensitive_enabled)
        mod = types.ModuleType("telethon.tl.functions.account")
        mod.GetContentSettingsRequest, mod.SetContentSettingsRequest = Get, Set

        async def client_call(req):
            if isinstance(req, Get):
                return types.SimpleNamespace(sensitive_enabled=enabled, sensitive_can_change=can)
            return True
        return mod, sent, client_call

    def test_sensitive_turned_on_once(self):
        tu = self.hub.tguser
        mod, sent, call = self.fake_telethon()
        with mock.patch.dict(sys.modules, {"telethon.tl.functions.account": mod}), \
                mock.patch.object(tu, "configured", return_value=True), mock.patch.object(tu, "client", mock.AsyncMock(return_value=call)):
            self.assertTrue(run(tu.ensure_sensitive()))
            self.assertTrue(run(tu.ensure_sensitive()))
        self.assertEqual(sent, [True])

    def test_sensitive_not_allowed_waits_a_week(self):
        tu = self.hub.tguser
        mod, sent, call = self.fake_telethon(can=False)
        cl = mock.AsyncMock(return_value=call)
        with mock.patch.dict(sys.modules, {"telethon.tl.functions.account": mod}), \
                mock.patch.object(tu, "configured", return_value=True), mock.patch.object(tu, "client", cl):
            self.assertFalse(run(tu.ensure_sensitive()))
            self.assertFalse(run(tu.ensure_sensitive()))
        self.assertEqual(sent, [])
        self.assertEqual(cl.await_count, 1)

    def test_scan_account_started_live(self):
        for f in ("main.py", "standalone.py"):
            src = open(os.path.join(ROOT, "app", f), encoding="utf-8").read()
            self.assertIn("scan_account_live", src, f)
            self.assertIn("scan_user.resume_live()", src, f)
        src = open(os.path.join(ROOT, "app", "tguser", "manager.py"), encoding="utf-8").read()
        self.assertIn('self is getattr(self.hub, "tguser", None)', src)       # forward rules: the personal account only

    def test_live_file_wakes_the_storage_copy(self):
        vc = self.hub.vault_copy

        async def go():
            t = asyncio.create_task(vc.nap(30))
            await asyncio.sleep(0)
            vc.wake()
            return await asyncio.wait_for(t, 2)
        self.assertTrue(run(go()))


# ================================================================================================ the scan banner
class ScanBannerTests(Base):
    def test_live_banner_and_panel_button(self):
        ss = self.hub.scan_select
        v = self.hub.vault
        v.news = mock.AsyncMock()
        run(ss.news("סריקה מלאה", "2 קבוצות", []))
        kw = v.news.await_args.kwargs
        self.assertEqual(kw["markup"]["inline_keyboard"][0][0]["callback_data"], "ss:pm")
        k0 = kw["key"]
        run(ss.news("סריקה מלאה", "", [], done=True))
        run(ss.news("סריקה מלאה", "", []))
        self.assertNotEqual(v.news.await_args.kwargs["key"], k0)            # the next scan: a new banner
        rows = v.control_rows() if hasattr(v, "control_rows") else []
        self.assertTrue(any(b.get("callback_data") == "ss:pm" for r in rows for b in r))


# ================================================================================================ helper bots
class HelperTests(Base):
    def setUp(self):
        super().setUp()
        self.hub.tg = self.tg = MemberTG()
        self.hb = self.hub.helpers

    def add(self, bot_id=777, name="helper1", fail=None):
        self.db.x("INSERT INTO helper_bots(bot_id,username,token,added,enabled) VALUES(?,?,?,?,1)", (bot_id, name, "x", time.time()))
        h = HelperTG(fail)
        self.hb._clients[bot_id] = h
        self.hb._rows = None
        return h

    def test_copies_shared_between_free_bots(self):
        h = self.add()
        self.tg.member[(-2001, 777)] = "administrator"
        self.tg.member[(-1009, 777)] = "member"
        for i in range(4):
            run(self.vp.send(-2001, "copyMessage", from_chat_id=-1009, message_id=10 + i))
        self.assertEqual(len(h.of("copyMessage")), 2)
        self.assertEqual(len(self.tg.of("copyMessage")), 2)
        self.assertEqual(self.hb.today(), {0: 2, 777: 2})
        self.assertIn("helper1 2", self.hb.stats_line())

    def test_library_files_and_missing_groups_stay_on_the_main_bot(self):
        h = self.add()
        self.tg.member[(-2001, 777)] = "administrator"                      # not in the storage group
        run(self.vp.send(-2001, "copyMessage", from_chat_id=-1009, message_id=10))
        run(self.vp.send(-2001, "copyMessage", from_chat_id=-1009, message_id=11))
        self.tg.member[(-1009, 777)] = "member"
        self.hb._member.clear()
        run(self.vp.send(-2001, "copyMessage", from_chat_id=5, message_id=12))     # the bot's own library
        run(self.vp.send(-2001, "copyMessage", from_chat_id=5, message_id=13))
        self.assertEqual(h.calls, [])
        self.assertEqual(len(self.tg.of("copyMessage")), 4)

    def test_posts_stay_on_the_main_bot(self):
        h = self.add()
        self.tg.member[(-2001, 777)] = self.tg.member[(-1009, 777)] = "administrator"
        with mock.patch.object(self.vp, "_free_at", side_effect=lambda c, w: 0 if w else 99):
            run(self.vp.send(-2001, "sendPhoto", photo="P", caption="x"))
        self.assertEqual(h.calls, [])

    def test_a_helper_that_fails_hands_back(self):
        h = self.add(fail=(403, "Forbidden: bot is not a member of the supergroup chat"))
        self.tg.member[(-2001, 777)] = self.tg.member[(-1009, 777)] = "administrator"
        with mock.patch.object(self.vp, "_free_at", side_effect=lambda c, w: 0 if w else 99):
            r = run(self.vp.send(-2001, "copyMessage", from_chat_id=-1009, message_id=10))
        self.assertTrue(r.get("message_id"))
        self.assertEqual(len(h.calls), 1)
        self.assertEqual(len(self.tg.of("copyMessage")), 1)                  # the main bot did it
        self.assertFalse(run(self.hb.in_chat(777, -2001)))                    # left out there for a while

    def test_batch_copy_counts_every_file(self):
        h = self.add()
        self.tg.member[(-2001, 777)] = self.tg.member[(-1009, 777)] = "administrator"
        with mock.patch.object(self.vp, "_free_at", side_effect=lambda c, w: 0 if w else 99):
            r = run(self.vp.send(-2001, "copyMessages", from_chat_id=-1009, message_ids=[1, 2, 3]))
        self.assertIsInstance(r, list)
        self.assertEqual(h.of("copyMessages")[0]["message_ids"], [1, 2, 3])
        self.assertEqual(self.hb.today()[777], 3)

    def test_private_group_allows_helpers(self):
        self.add()
        self.db.meta_set("owner_vault", '{"chat_id": -3001, "title": "x", "topics": {}}')
        self.tg.members = 3
        with self.assertRaises(PostsError):
            run(self.vp._check_owner_only(-3001))
        self.tg.member[(-3001, 777)] = "administrator"
        self.hb._member.clear()
        run(self.vp._check_owner_only(-3001))                                 # the third member is a helper bot

    def test_add_validates_and_keeps_the_token_encrypted(self):
        token = "123456:" + "A" * 35

        class FakeTG:
            def __init__(self, tok, client):
                self.tok = tok

            async def call(self, method, **p):
                if self.tok != token:
                    raise TGError(method, "Unauthorized", 401)
                return {"id": 888, "is_bot": True, "username": "h2"}
        with mock.patch("app.helper_bots.TG", FakeTG):
            with self.assertRaises(ValueError):
                run(self.hb.add("nope"))
            with self.assertRaises(ValueError):
                run(self.hb.add("999:" + "B" * 35))
            r = run(self.hb.add(token))
        self.assertEqual(r, {"bot_id": 888, "username": "h2"})
        row = self.db.one("SELECT token FROM helper_bots WHERE bot_id=888")
        self.assertNotIn(token, row["token"])
        self.assertEqual(decrypt(self.hub.s.secret_key, row["token"]), token)
        self.hb.remove(888)
        self.assertEqual(self.hb.rows(), [])

    def test_command_deletes_the_token_message(self):
        run(self.hb.command(1, 1, 55, ""))
        self.assertEqual(self.tg.of("deleteMessage")[0]["message_id"], 55)
        self.assertIn("addhelper", self.tg.sent[-1][1])

    def test_caption_of_a_helper_file_is_edited_by_that_helper(self):
        h = self.add()
        dd = self.hub.dedupe
        dd._scan_id = mock.AsyncMock(return_value=0)
        dd._pace_edit = mock.AsyncMock()
        m = types.SimpleNamespace(id=10, sender_id=777, out=False)
        self.assertTrue(run(dd._edit_caption(-1009, m, "new", 111, None, None)))
        self.assertEqual(h.of("editMessageCaption")[0]["caption"], "new")
        self.assertFalse(self.tg.of("editMessageCaption"))

    def test_screen_shows_where_a_helper_is_missing(self):
        self.add()
        text, kb = run(self.hb.screen())
        self.assertIn("helper1", text)
        self.assertIn("חסר", text)
        self.assertEqual(kb["inline_keyboard"][0][0]["callback_data"], "hb:rm:777")


# ================================================================================================ where to watch
class WatchTests(Base):
    def test_needs_subtitles(self):
        self.assertFalse(W.needs_subs({"orig_lang": "he"}))
        self.assertFalse(W.needs_subs({"orig_lang": "", "countries": '["IL"]'}))
        self.assertFalse(W.needs_subs({"orig_lang": "en"}, "sub"))
        self.assertFalse(W.needs_subs({"orig_lang": "en"}, "dub"))
        self.assertFalse(W.needs_subs({"orig_lang": "en"}, "hard"))
        self.assertTrue(W.needs_subs({"orig_lang": "en"}, ""))
        self.assertTrue(W.needs_subs({"orig_lang": "", "countries": '["US","IL"]'}))

    def test_choice_per_user(self):
        self.assertEqual(W.get(self.db, 5), "auto")
        W.put(self.db, 5, "telegram")
        self.assertEqual(W.get(self.db, 5), "telegram")
        self.assertEqual(W.get(self.db, 6), "auto")
        with self.assertRaises(ValueError):
            W.put(self.db, 5, "vlc")
        W.put(self.db, 5, "auto")
        self.assertEqual(self.db.meta_get("watch:5", "x"), "")

    def test_item_marks_files_for_telegram(self):
        mid, sids = add_title(self.db, "Film", "movie", ((0, 0), (0, 0)))
        self.db.x("UPDATE movies SET orig_lang='en' WHERE id=?", (mid,))
        self.db.x("UPDATE movie_sources SET flags='hard' WHERE id=?", (sids[0],))
        it = self.hub.movies.item(mid)
        tg = {s["id"]: s["tg"] for s in it["sources"]}
        self.assertEqual(tg, {sids[0]: True, sids[1]: False})
        self.db.x("UPDATE movies SET orig_lang='he' WHERE id=?", (mid,))
        self.assertTrue(all(s["tg"] for s in self.hub.movies.item(mid)["sources"]))

    def test_page_and_api(self):
        html = open(os.path.join(ROOT, "web", "movies.html"), encoding="utf-8").read()
        for s in ('fon("watch_choice")', "/api/movies/watchmode", "watchInTelegram", "איפה לצפות"):
            self.assertIn(s, html)
        src = open(os.path.join(ROOT, "app", "movies", "web_extra.py"), encoding="utf-8").read()
        self.assertIn('@app.post("/api/movies/watchmode")', src)


# ================================================================================================ the switches
class SwitchTests(unittest.TestCase):
    def test_registered_and_on(self):
        from app import features, newdefaults
        self.assertEqual(len(newdefaults.V2404_NEW), 8)
        for k in newdefaults.V2404_NEW:
            self.assertIn(k, features.CATALOG, k)
            self.assertIn(k, features.LIVE, k)
        self.assertIn(("defaults:2.40.4", newdefaults.V2404_NEW), newdefaults.STEPS)


if __name__ == "__main__":
    unittest.main()
