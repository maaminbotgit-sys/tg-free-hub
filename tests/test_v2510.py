"""2.51.0: helper bots made by both accounts, as many as BotFather allows (20 each), going on by itself through
BotFather's waits; 🔞 every adult title to the adult group in one tap; /botlinks, the groups the bot is admin or member of."""
import asyncio
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.storage_crew import CrewError  # noqa: E402
from app.telegram import TGError  # noqa: E402
from tests.test_v234 import Fast, add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


def bf_error(text):
    from app.storage_crew import StorageCrew
    try:
        StorageCrew._refused(text)
    except CrewError as e:
        return e
    return None


class Base(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.crew = self.hub.db, self.hub.crew
        self.crew.sleep = mock.AsyncMock()
        if getattr(self.hub, "jobs", None) is not None:
            self.hub.jobs.tg = self.hub.tg                        # the jobs' Telegram is the test's one


class Account:
    """An account with its own BotFather: it makes `room` bots, then says 20; `waits` first answers are a wait."""

    def __init__(self, name, room, waits=0):
        self.name, self.room, self.waits, self.made = name, room, waits, []

    def configured(self):
        return True

    async def client(self):
        return SimpleNamespace(get_input_entity=mock.AsyncMock(return_value="BF"), owner=self)


class MakeTests(Base):
    def setup_accounts(self, me, scan):
        self.rows = []
        hb = self.hub.helpers

        async def add(token):
            bid = 900 + len(self.rows)
            self.rows.append({"bot_id": bid, "username": token.split("|")[1]})
            return {"bot_id": bid, "username": token.split("|")[1]}

        async def newbot(c, bf, name, usernames):
            a = c.owner
            if a.waits:
                a.waits -= 1
                raise bf_error("Sorry, too many attempts. Please try again in 120 seconds.")
            if len(a.made) >= a.room:
                raise bf_error("That I cannot do. You come to me asking for more than 20 bots. But you can't add more than 20.")
            u = f"{a.name}{len(a.made)}_bot"
            a.made.append(u)
            return f"1|{u}", u
        accts = [("me", me)] + ([("scan", scan)] if scan else [])
        return [mock.patch.object(self.crew, "accounts", return_value=accts),
                mock.patch.object(self.crew, "_newbot", side_effect=newbot),
                mock.patch.object(hb, "add", side_effect=add),
                mock.patch.object(hb, "rows", side_effect=lambda enabled_only=True: list(self.rows)),
                mock.patch.object(self.crew, "add_to_storage", mock.AsyncMock(return_value=(3, []))),
                mock.patch.object(self.hub.tguser, "configured", return_value=True),
                mock.patch.object(self.hub.tguser, "client", mock.AsyncMock(return_value="ADMIN"))]

    def go(self, me, scan, n=0, keep_going=True):
        ps = self.setup_accounts(me, scan)
        for p in ps:
            p.start()
        try:
            return run(self.crew.make(n, None, keep_going=keep_going))
        finally:
            for p in ps:
                p.stop()

    def test_both_accounts_up_to_their_limit(self):
        me, scan = Account("me", 3), Account("scan", 4)
        res = self.go(me, scan)
        self.assertEqual(len(res["made"]), 7)
        self.assertEqual((len(me.made), len(scan.made)), (3, 4))
        self.assertEqual((self.crew.made_by("me"), self.crew.made_by("scan")), (3, 4))
        self.assertTrue(self.crew.full("me") and self.crew.full("scan"))

    def test_it_waits_and_goes_on(self):
        me = Account("me", 2, waits=2)
        res = self.go(me, None)
        self.assertEqual(len(res["made"]), 2)
        waited = [c.args[0] for c in self.crew.sleep.await_args_list if c.args and c.args[0] >= 1 and c.args[0] != 8.0]
        self.assertTrue(waited)

    def test_a_wait_without_keep_going_moves_to_the_other_account(self):
        me, scan = Account("me", 5, waits=1), Account("scan", 5)
        res = self.go(me, scan, n=3, keep_going=False)
        self.assertEqual(len(res["made"]), 3)
        self.assertEqual(len(me.made), 0)
        self.assertEqual(len(scan.made), 3)
        self.assertTrue(any("לחכות" in p for p in res["problems"]))

    def test_seven_stops_at_seven(self):
        res = self.go(Account("me", 20), Account("scan", 20), n=7, keep_going=False)
        self.assertEqual(len(res["made"]), 7)

    def test_admin_rights_given_by_the_personal_account(self):
        ps = self.setup_accounts(Account("me", 0), Account("scan", 1))
        for p in ps:
            p.start()
        try:
            run(self.crew.make(0, None, keep_going=True))
            self.assertEqual(self.crew.add_to_storage.await_args[0][0], "ADMIN")
        finally:
            for p in ps:
                p.stop()

    def test_stop_ends_the_wait(self):
        me = Account("me", 5, waits=50)

        async def nap(secs):
            self.crew._stop = True
        self.crew.sleep = mock.AsyncMock(side_effect=nap)
        res = self.go(me, None)
        self.assertEqual(res["made"], [])

    def test_no_account(self):
        with mock.patch.object(self.crew, "accounts", return_value=[]):
            with self.assertRaises(CrewError):
                run(self.crew.make(0))

    def test_both_full(self):
        self.db.meta_set("crew:full:me", "1")
        with mock.patch.object(self.crew, "accounts", return_value=[("me", Account("me", 0))]):
            with self.assertRaises(CrewError):
                run(self.crew.make(0))

    def test_the_wait_is_read_from_botfather(self):
        e = bf_error("Too many attempts. Please try again in 3456 seconds.")
        self.assertEqual(e.wait.seconds, 3456)
        self.assertTrue(getattr(bf_error("you can't add more than 20 bots"), "limit", False))


class MaxRunTests(Base):
    def test_screen_buttons(self):
        with mock.patch.object(self.crew, "accounts", return_value=[("me", Account("me", 1)), ("scan", Account("scan", 1))]):
            text, kb = self.crew.screen()
            data = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
            self.assertIn("crew:max", data)
            self.assertIn("crew:make:7", data)
            self.assertIn("🧑‍💻 חשבון הסריקה יצר 0", text)
            self.db.meta_set("crew:max", "7")
            self.db.meta_set("crew:resume_at", str(int(time.time()) + 600))
            text, kb = self.crew.screen()
            data = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
            self.assertIn("crew:stopmax", data)
            self.assertNotIn("crew:max", data)
            self.assertIn("ממשיך ב-", text)
            self.db.meta_set("crew:max", "")
            self.db.meta_set("crew:full:me", "1")
            self.db.meta_set("crew:full:scan", "1")
            _t, kb = self.crew.screen()
            self.assertFalse([b for row in kb["inline_keyboard"] for b in row if b["callback_data"] in ("crew:max", "crew:make:7")])

    def test_the_run_in_the_background_and_its_report(self):
        async def go():
            with mock.patch.object(self.crew, "accounts", return_value=[("me", Account("me", 1))]), \
                    mock.patch.object(self.crew, "make", mock.AsyncMock(return_value={"made": ["@a_bot"], "problems": []})) as mk:
                self.db.meta_set("crew:full:me", "1")
                self.assertTrue(self.crew.start_max(7))
                self.assertFalse(self.crew.start_max(7))
                await (self.crew._job.task if self.crew._job is not None else self.crew._task)   # 2.51.1: a task
                return mk
        mk = run(go())
        self.assertEqual(mk.await_args[0][0], 0)
        self.assertTrue(mk.await_args[1]["keep_going"])
        self.assertEqual(self.db.meta_get("crew:full:me"), "")          # pressed again: BotFather is asked again
        self.assertEqual(self.db.meta_get("crew:max"), "")
        self.assertTrue(any("נוצרו עכשיו 1" in str(c) for c in self.hub.tg.calls + self.hub.tg.sent))

    def test_resumes_after_a_restart(self):
        self.db.meta_set("crew:max", "7")
        seen = []

        async def go():
            with mock.patch.object(self.crew, "_launch_max", side_effect=lambda chat, resumed: seen.append((chat, resumed))):
                n = [0]

                async def sl(secs):
                    n[0] += 1
                    if n[0] > 2:
                        raise asyncio.CancelledError
                self.crew.sleep = sl
                try:
                    await self.crew.loop()
                except asyncio.CancelledError:
                    pass
                await asyncio.sleep(0)
        run(go())
        self.assertIn((7, True), seen)

    def test_stop_button(self):
        self.db.meta_set("crew:max", "7")
        run(self.crew.callback(1, 7, "crew:stopmax", "cb", None))
        self.assertTrue(self.crew._stop)
        self.assertFalse(self.crew.running())


class AdultTests(Base):
    def adult_on(self):
        return [mock.patch.object(self.hub.vault_posts, "target", side_effect=lambda k: {"key": "a", "chat_id": -300, "topics": {}}
                                  if k == "a" else None),
                mock.patch("app.features.on", side_effect=lambda k: True)]

    def test_the_button_only_with_an_adult_group(self):
        _t, kb = self.crew.screen()
        self.assertNotIn("crew:adult", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])
        ps = self.adult_on()
        for p in ps:
            p.start()
        try:
            with mock.patch.object(self.hub.adult, "adult_ids", return_value={1, 2, 3}):
                _t, kb0 = self.crew.screen(5)                              # someone else: no adult lines
                text, kb = self.crew.screen(777)
        finally:
            for p in ps:
                p.stop()
        self.assertIn("crew:adult", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])
        self.assertNotIn("crew:adult", [b["callback_data"] for row in kb0["inline_keyboard"] for b in row])
        self.assertIn("🔞 בקבוצת המבוגרים: 0 כותרים מתוך 3", text)

    def test_the_button_queues_every_adult_title(self):
        ps = self.adult_on()
        for p in ps:
            p.start()
        try:
            with mock.patch.object(self.hub.restrict, "is_owner", return_value=True), \
                    mock.patch.object(self.hub.adult, "adult_ids", return_value={1}), \
                    mock.patch.object(self.hub.adultmove, "fill", return_value=12) as fill:
                run(self.crew.callback(1, 7, "crew:adult", "cb", None))
        finally:
            for p in ps:
                p.stop()
        self.assertTrue(fill.call_args[1].get("force"))
        self.assertIn("12 כותרים למבוגרים", self.hub.tg.sent[-1][1])

    def test_only_the_owner(self):
        with mock.patch.object(self.hub.restrict, "is_owner", return_value=False), \
                mock.patch.object(self.hub.adultmove, "fill") as fill:
            run(self.crew.callback(5, 7, "crew:adult", "cb", None))
        fill.assert_not_called()

    def test_real_fill_queues_adult_titles(self):
        mid, _ = add_title(self.db, "למבוגרים")
        with mock.patch.object(self.hub.vault_posts, "target", side_effect=lambda k: {"key": "a", "chat_id": -300, "topics": {}}
                               if k == "a" else None), \
                mock.patch.object(self.hub.adult, "adult_ids", return_value={mid}), \
                mock.patch.object(self.hub.vault_posts, "wants", return_value=True):
            self.db.meta_set("adultmove:fill_day", "today-already")
            n = self.crew.push_adults()
        self.assertEqual(n, 1)
        self.assertTrue(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='a' AND movie_id=? AND prio>=1", (mid,)))


class BotLinksTests(Base):
    def setUp(self):
        super().setUp()
        self.bl = self.hub.botlinks
        self.bl.sleep = mock.AsyncMock()

    def tg(self, chats):
        """chats: {chat_id: (getChat dict | None, status, member extras)}"""
        made = []

        async def call(method, **p):
            if method == "getMe":
                return {"id": 42, "username": "hubbot"}
            if method == "getChat":
                c = chats.get(p["chat_id"])
                if c is None or c[0] is None:
                    raise TGError("getChat", "Bad Request: chat not found", 400)
                return c[0]
            if method == "getChatMember":
                c = chats[p["chat_id"]]
                return {"status": c[1], **(c[2] if len(c) > 2 else {})}
            if method == "createChatInviteLink":
                made.append(p["chat_id"])
                return {"invite_link": f"https://t.me/+new{len(made)}"}
            return True
        return mock.patch.object(self.hub.tg, "call", side_effect=call), made

    def test_roles_and_links(self):
        chats = {-1001001: ({"title": "ציבורית", "username": "pub"}, "member"),
                 -1001002: ({"title": "עם קישור", "invite_link": "https://t.me/+abc"}, "administrator", {"can_invite_users": True}),
                 -1001003: ({"title": "מנהל פרטית"}, "administrator", {"can_invite_users": True}),
                 -1001004: ({"title": "חבר פרטית"}, "member"),
                 -1001005: ({"title": "יצא"}, "left"),
                 -1001006: (None, "left")}
        p, made = self.tg(chats)
        with p, mock.patch.object(self.bl, "chats", return_value=sorted(chats)):
            rows = run(self.bl.collect())
        by = {r["chat_id"]: r for r in rows}
        self.assertEqual(set(by), {-1001001, -1001002, -1001003, -1001004})
        self.assertEqual((by[-1001001]["link"], by[-1001001]["role"]), ("https://t.me/pub", "member"))
        self.assertEqual(by[-1001002]["link"], "https://t.me/+abc")
        self.assertEqual((by[-1001003]["link"], by[-1001003]["kind"]), ("https://t.me/+new1", "invite"))
        self.assertEqual((by[-1001004]["link"], by[-1001004]["kind"]), ("https://t.me/c/1004/1", "member"))
        self.assertEqual(made, [-1001003])
        self.assertEqual([r["role"] for r in rows][:2], ["admin", "admin"])

    def test_cached_for_a_day_and_its_own_link_kept(self):
        chats = {-1001003: ({"title": "מנהל פרטית"}, "administrator", {"can_invite_users": True})}
        p, made = self.tg(chats)
        with p, mock.patch.object(self.bl, "chats", return_value=[-1001003]):
            run(self.bl.collect())
            run(self.bl.collect())
            run(self.bl.collect(fresh=True))
        self.assertEqual(made, [-1001003])                                   # its own link is used again, not made again

    def test_where_the_list_comes_from(self):
        self.db.conn.executescript("CREATE TABLE IF NOT EXISTS bot_groups(chat_id INTEGER PRIMARY KEY, member INTEGER NOT NULL DEFAULT 0, "
                                   "checked REAL NOT NULL DEFAULT 0, tried REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '')")
        self.db.x("INSERT OR REPLACE INTO bot_groups(chat_id, member) VALUES(-2001, 1), (-2002, 0)")
        self.db.x("INSERT INTO files(chat_id,message_id,file_id,file_unique_id,kind,name,size,added) VALUES(-2003,1,'f','u','video','a',1,1)")
        ids = self.bl.chats()
        self.assertIn(-1009, ids)                                         # the storage group
        self.assertIn(-2001, ids)
        self.assertIn(-2003, ids)
        self.assertNotIn(-2002, ids)

    def test_text_and_send(self):
        rows = [{"chat_id": -1, "title": "א", "role": "admin", "link": "https://t.me/a", "kind": "public"},
                {"chat_id": -2, "title": "ב", "role": "member", "link": "https://t.me/c/2/1", "kind": "member"}]
        t = self.bl.text(rows)
        self.assertIn("👑 מנהל ב-1 · 👤 חבר ב-1", t)
        self.assertIn("🌐 א\nhttps://t.me/a", t)
        with mock.patch.object(self.bl, "collect", mock.AsyncMock(return_value=rows)):
            self.assertEqual(run(self.bl.send(7)), 2)
        self.assertIn("https://t.me/a", self.hub.tg.sent[-1][1])

    def test_command_menu_and_crew_button(self):
        import inspect
        from app import bot
        from app.polling import ADMIN_COMMANDS
        self.assertIn('"/botlinks"', inspect.getsource(bot))
        self.assertIn("botlinks", [c for c, _ in ADMIN_COMMANDS])
        _t, kb = self.crew.screen()
        self.assertIn("crew:links", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])


class DoneTests(Base):
    """2.51.0: what is built the current way is not built again - no double work."""

    def posts(self, tkey, ids, layout=2):
        for pid in ids:
            self.db.x("INSERT INTO vp_posts(tkey, movie_id, chat_id, post_id, layout) VALUES(?,?,?,?,?)", (tkey, pid, -5, 50 + pid, layout))

    def test_rebuild_all_skips_what_is_built(self):
        posts = self.hub.vault_posts
        self.posts("v", [1, 2, 3])
        posts.mark_done("v", 2)
        with mock.patch.object(posts, "targets", return_value=[{"key": "v", "chat_id": -5, "topics": {}, "layout": "group"}]):
            n = self.crew.rebuild_all()
        self.assertEqual(n, 2)
        self.assertEqual(self.crew.last_skipped["done"], 1)
        self.assertEqual(self.db.one("SELECT layout FROM vp_posts WHERE tkey='v' AND movie_id=2")["layout"], 2)
        with mock.patch.object(posts, "targets", return_value=[{"key": "v", "chat_id": -5, "topics": {}, "layout": "group"}]):
            self.assertEqual(self.crew.rebuild_all(), 0)                 # pressed again: nothing twice

    def test_adult_titles_are_not_rebuilt_where_they_leave(self):
        posts = self.hub.vault_posts
        self.posts("v", [1, 2])
        self.posts("a", [2])
        ts = [{"key": "v", "chat_id": -5, "topics": {}, "layout": "group"}, {"key": "a", "chat_id": -6, "topics": {}, "layout": "group"}]
        with mock.patch.object(posts, "targets", return_value=ts), mock.patch.object(self.crew, "_moving_adults", return_value={2}):
            n = self.crew.rebuild_all()
        self.assertEqual(n, 2)                                            # v:1 and a:2
        self.assertEqual(self.crew.last_skipped["adult"], 1)

    def test_a_rebuild_marks_it_and_the_runner_and_count_skip_it(self):
        rl = self.hub.relayout
        posts = self.hub.vault_posts
        self.posts("v", [7, 8], layout=1)
        with mock.patch.object(posts, "reorder", mock.AsyncMock(return_value={})), mock.patch.object(posts, "huge", return_value=False):
            self.assertTrue(run(rl.rebuild({"key": "v", "chat_id": -5}, 7)))
        self.assertTrue(posts.is_done("v", 7))
        self.assertEqual(rl._next_old("v", 10), [8])                      # built: no runner takes it again
        self.assertEqual(self.crew.left("v")[0], 1)
        with mock.patch.object(posts, "targets", return_value=[{"key": "v", "chat_id": -5, "topics": {}, "layout": "group"}]):
            self.assertIn("✅ 1 כבר בנויים נכון", self.crew.screen()[0])

    def test_caption_fixer_skips_built_posts(self):
        posts = self.hub.vault_posts
        oc = self.hub.origrecap
        for pid in (1, 2):
            self.db.x("INSERT INTO vp_files(tkey, source_id, movie_id, post, msg_id, chat_id, added) VALUES('v',?,?,?,?,?,1)",
                      (pid, pid, pid, 100 + pid, -5))
        posts.mark_done("v", 1)
        seen = []
        orig = self.db.q

        def q(sql, args=()):
            rows = orig(sql, args)
            if "SELECT DISTINCT post FROM vp_files" in sql:
                seen.extend(int(r["post"]) for r in rows)
            return rows
        with mock.patch.object(self.db, "q", side_effect=q):
            try:
                run(oc.round({"key": "v", "chat_id": -5, "topics": {}}, 10))
            except Exception:  # noqa: BLE001 - only which posts it picked matters here
                pass
        self.assertEqual(seen, [2])

    def test_needs_orig_captions(self):
        with mock.patch("app.features.on", side_effect=lambda k: k != "orig_captions"):
            self.hub.vault_posts.mark_done("v", 9)
        self.assertFalse(self.hub.vault_posts.is_done("v", 9))


class HuntTests(Base):
    """2.51.0 adult_hunt: TMDB adult titles without a file are looked for by their Hebrew, English and Israeli names."""

    def setUp(self):
        super().setUp()
        self.h = self.hub.adulthunt
        self.h.sleep = mock.AsyncMock()
        self.hub.adult.ensure() if hasattr(self.hub.adult, "ensure") else None

    def tmdb_title(self, tid, title, orig, year, pop=1.0):
        self.db.x("INSERT OR REPLACE INTO adult_titles(tmdb_id,kind,tiers,by_flag,by_cert,updated,title,orig_title,year,popularity) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)", (tid, "movie", "core", 1, 0, "x", title, orig, year, pop))

    def names(self, tid, names, year):
        self.db.x("INSERT OR REPLACE INTO adult_hunt(tmdb_id,names,year) VALUES(?,?,?)", (tid, __import__("json").dumps(names), year))

    def test_names_from_tmdb(self):
        self.tmdb_title(55, "תשוקה אסורה", "Verbotene Lust", 2001)

        class T:
            async def get(self, path, **kw):
                if path.endswith("/alternative_titles"):
                    return {"titles": [{"iso_3166_1": "IL", "title": "תשוקה בלילה"}, {"iso_3166_1": "IL", "title": "תשוקה אסורה"}]}
                if path.endswith("/translations"):
                    return {"translations": [{"iso_639_1": "en", "data": {"title": "Forbidden Lust"}},
                                             {"iso_639_1": "ja", "data": {"title": "禁じられた"}}]}
                return {"title": "Forbidden Lust"}
        out = run(self.h.fetch_names({"tmdb_id": 55, "title": "תשוקה אסורה", "orig_title": "Verbotene Lust", "year": 2001}, T()))
        self.assertEqual(out, ["תשוקה אסורה", "Forbidden Lust", "תשוקה בלילה", "Verbotene Lust"])
        self.assertEqual(self.h.names_of(55), out)

    def test_short_or_one_word_names(self):
        self.assertFalse(self.h.usable("Love"))
        self.assertTrue(self.h.usable("Desires"))
        self.assertTrue(self.h.usable("Hot Love"))

    def test_match_rules(self):
        self.tmdb_title(1, "תשוקה אסורה", "Forbidden Lust", 2001)
        self.tmdb_title(2, "Desires", "Desires", 1999)
        self.names(1, ["תשוקה אסורה", "Forbidden Lust"], 2001)
        self.names(2, ["Desires"], 1999)
        idx = self.h.index()
        self.assertEqual(self.h.match(idx, "Forbidden.Lust.2001.1080p.mkv"), 1)
        self.assertEqual(self.h.match(idx, "forbidden_lust.mkv"), 1)
        self.assertEqual(self.h.match(idx, "תשוקה אסורה 2002"), 1)                # one year off is fine
        self.assertEqual(self.h.match(idx, "Forbidden.Lust.2015.mkv"), 0)         # another film of that name
        self.assertEqual(self.h.match(idx, "Forbidden.Lusty.mkv"), 0)
        self.assertEqual(self.h.match(idx, "Desires.mkv"), 0)                     # one word needs the year
        self.assertEqual(self.h.match(idx, "Desires (1999).mkv"), 2)

    def test_only_titles_without_a_file(self):
        self.tmdb_title(1, "א", "Forbidden Lust", 2001, pop=5)
        self.tmdb_title(2, "ב", "Other One", 2002, pop=9)
        mid, _ = add_title(self.db, "Other One", tmdb_id=2)
        self.assertEqual([r["tmdb_id"] for r in self.h.missing()], [1])

    def test_scan_local_finds_and_attach_sends_to_adults(self):
        self.tmdb_title(1, "תשוקה אסורה", "Forbidden Lust", 2001)
        self.names(1, ["תשוקה אסורה", "Forbidden Lust"], 2001)
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text,kind,file_name,size) VALUES(-1007,5,1,'d','',?,?,?)",
                  ("video", "Forbidden.Lust.2001.720p.mkv", 900 * 2**20))
        self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text,kind,file_name) VALUES(-1007,6,1,'d','',?,?)",
                  ("video", "Something.Else.mkv"))
        hits = self.h.scan_local(full=True)
        self.assertEqual([(t, r["msg_id"]) for t, r in hits], [(1, 5)])
        with mock.patch.object(self.hub.adult, "classify", return_value=True) as cl:
            self.assertEqual(self.h.attach(1, [r for _t, r in hits], "local"), 1)
            self.assertEqual(self.h.attach(1, [r for _t, r in hits], "local"), 0)   # never twice
        m = self.db.one("SELECT * FROM movies WHERE tmdb_id=1")
        self.assertEqual((m["title"], m["title_en"], m["year"]), ("תשוקה אסורה", "Forbidden Lust", 2001))
        s = self.db.one("SELECT * FROM movie_sources WHERE movie_id=?", (m["id"],))
        self.assertEqual((s["ref"], s["quality"], s["src"]), ("g:-1007:5", "720p", "grp"))
        cl.assert_called_with(m["id"])
        self.assertTrue(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='a' AND movie_id=? AND prio=1", (m["id"],)))
        self.assertEqual(self.h.missing(), [])
        self.assertEqual(self.h.scan_local(), [])                              # only what is new since

    def test_a_file_the_catalog_has_is_left(self):
        self.tmdb_title(1, "תשוקה אסורה", "Forbidden Lust", 2001)
        mid, sids = add_title(self.db, "סרט אחר", chat=-1007)
        ref = self.db.one("SELECT ref, chat_id, msg_id FROM movie_sources WHERE id=?", (sids[0],))
        self.assertEqual(self.h.attach(1, [{"chat_id": ref["chat_id"], "msg_id": ref["msg_id"], "file_name": "x.mkv"}], "local"), 0)

    def test_search_in_telegram_by_both_accounts(self):
        self.tmdb_title(1, "תשוקה אסורה", "Forbidden Lust", 2001)
        self.names(1, ["תשוקה אסורה", "Forbidden Lust"], 2001)

        def msg(chat, mid, name, text=""):
            return SimpleNamespace(chat_id=chat, id=mid, message=text, date=None, video=object(), document=SimpleNamespace(id=9),
                                   file=SimpleNamespace(name=name, mime_type="video/mp4", size=900 * 2**20, duration=4000))
        found = {"תשוקה אסורה": [msg(-1008, 1, "תשוקה.אסורה.2001.mkv"), msg(5, 2, "תשוקה.אסורה.mkv")],
                 "Forbidden Lust": [msg(-1008, 3, "Forbidden.Lust.mkv"), msg(-1008, 4, "Other.mkv")]}
        used = []

        async def search(user, q):
            used.append((user, q))
            return found.get(q, [])
        with mock.patch.object(self.h, "accounts", return_value=[("scan", "S"), ("me", "M")]), \
                mock.patch.object(self.h, "search", side_effect=search), \
                mock.patch.object(self.hub.adult, "classify", return_value=True):
            out = run(self.h.search_round())
        self.assertEqual(out["files"], 2)
        self.assertEqual(used, [("S", "תשוקה אסורה"), ("M", "Forbidden Lust")])
        self.assertEqual({r["msg_id"] for r in self.db.q("SELECT msg_id FROM adult_hits")}, {1, 3})
        self.assertTrue(self.db.one("SELECT 1 FROM adult_hunt WHERE tmdb_id=1 AND searched>0"))
        self.assertEqual(run(self.h.search_round())["queries"], 0)                # searched: not again for 14 days

    def test_daily_limit_and_flood_wait(self):
        self.tmdb_title(1, "תשוקה אסורה", "Forbidden Lust", 2001)
        self.names(1, ["תשוקה אסורה", "Forbidden Lust"], 2001)

        class Flood(Exception):
            seconds = 300
        su = SimpleNamespace(configured=lambda: True)
        with mock.patch.object(self.hub.g2, "scan_user", su, create=True), \
                mock.patch.object(self.hub.tguser, "configured", return_value=False), \
                mock.patch("app.features.on", side_effect=lambda k: True), \
                mock.patch.object(self.h, "search", mock.AsyncMock(side_effect=Flood())):
            run(self.h.search_round())
            self.assertGreater(float(self.db.meta_get("ahunt:wait:scan")), time.time())
            self.assertEqual(self.h.accounts(), [])
        self.db.meta_set("ahunt:wait:scan", "0")
        self.db.meta_set(f"ahunt:q:scan:{__import__('app.features', fromlist=['today']).today()}", "150")
        self.assertEqual(self.h.left_today("scan"), 0)

    def test_the_crew_button_and_line(self):
        self.tmdb_title(1, "תשוקה אסורה", "Forbidden Lust", 2001)
        with mock.patch.object(self.hub.vault_posts, "target", side_effect=lambda k: {"key": "a", "chat_id": -300, "topics": {}}
                               if k == "a" else None), \
                mock.patch("app.features.on", side_effect=lambda k: True), \
                mock.patch.object(self.hub.adult, "adult_ids", return_value={1}):
            text, kb = self.crew.screen(777)
            self.assertIn("crew:hunt", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])
            self.assertIn("🔎 חיפוש מבוגרים מ-TMDB: 1 כותרים, ל-1 אין עדיין קובץ", text)
            with mock.patch.object(self.h, "round", mock.AsyncMock(return_value={"names": 1, "local": 2, "queries": 3, "files": 4})):
                async def go():
                    await self.crew.callback(777, 7, "crew:hunt", "cb", None)
                    await asyncio.sleep(0.05)
                run(go())
        self.assertTrue(any("4 קבצים חדשים" in str(c) for c in self.hub.tg.calls + self.hub.tg.sent))


if __name__ == "__main__":
    unittest.main()
