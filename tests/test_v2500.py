"""2.50.0 storage_anon: 🕶 the personal account, the scan account, the bot and its helpers post anonymously in the storage
groups (every other right kept); who sent each message is noted, so the caption fixers still edit with the right one."""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.telegram import TGError  # noqa: E402
from app import features  # noqa: E402
from tests.test_v234 import Fast, add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class Base(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.an = self.hub.db, self.hub.anon
        self.an.sleep = mock.AsyncMock()


class Rights:
    def __init__(self, **kw):
        self.kw = kw

    def __getattr__(self, k):
        return self.kw.get(k, False)

    def to_dict(self):
        return {"_": "ChatAdminRights", **self.kw}


class ApplyTests(Base):
    def account(self, parts, broadcast=False):
        edits = []

        async def call(req):
            if req[0] == "get":
                p = parts.get(req[2])
                if isinstance(p, Exception):
                    raise p
                return SimpleNamespace(participant=p)
            edits.append(req)
            return True
        c = SimpleNamespace(get_entity=mock.AsyncMock(return_value=SimpleNamespace(broadcast=broadcast, id=1)),
                            get_input_entity=mock.AsyncMock(side_effect=lambda x: x))
        c.__call__ = call
        return c, edits

    def go(self, c, want=True):
        tgu = self.hub.tguser
        C = type("C", (), {"__call__": lambda s, req: c.__call__(req), "get_entity": c.get_entity,
                            "get_input_entity": c.get_input_entity})()
        with mock.patch.object(tgu, "configured", return_value=True), mock.patch.object(tgu, "client", mock.AsyncMock(return_value=C)), \
                mock.patch.object(tgu, "peer", mock.AsyncMock(return_value="P")), \
                mock.patch.object(self.an, "_participant_request", side_effect=lambda ch, u: ("get", ch, u)), \
                mock.patch.object(self.an, "_edit_request", side_effect=lambda ch, u, r, rank: ("edit", u, r, rank)), \
                mock.patch.object(self.an, "_rights", side_effect=lambda old, a: ("rights", old, a)), \
                mock.patch.object(self.hub.tg, "call", mock.AsyncMock(return_value={"id": 55, "username": "amma_bot"})):
            return run(self.an.apply(want))

    def test_everyone_anonymous_other_rights_kept(self):
        owner = SimpleNamespace(admin_rights=Rights(change_info=True, delete_messages=True), rank="בעלים")
        bot = SimpleNamespace(admin_rights=Rights(post_messages=True, anonymous=False), rank="")
        c, edits = self.account({"me": owner, "amma_bot": bot})
        res = self.go(c)
        self.assertEqual(res["changed"], 2)
        self.assertEqual([e[1] for e in edits], ["me", "amma_bot"])
        self.assertEqual(edits[0][2], ("rights", owner.admin_rights, True))      # the same rights, anonymous added
        self.assertEqual(edits[0][3], "בעלים")                                   # the title stays
        self.assertTrue(self.an.on())

    def test_already_so_is_left(self):
        c, edits = self.account({"me": SimpleNamespace(admin_rights=Rights(anonymous=True), rank=""),
                                 "amma_bot": SimpleNamespace(admin_rights=Rights(anonymous=True), rank="")})
        res = self.go(c)
        self.assertEqual((res["changed"], res["same"]), (0, 2))
        self.assertFalse(edits)

    def test_what_failed_is_listed(self):
        c, _ = self.account({"me": SimpleNamespace(admin_rights=Rights(), rank=""),
                             "amma_bot": type("ChatAdminRequiredError", (Exception,), {})()})
        res = self.go(c)
        self.assertTrue(any("הבוט" in x and "ChatAdminRequired" in x for x in res["failed"]))
        self.assertIn("⚠️ לא הצלחתי לשנות", self.an.report(res, True))

    def test_a_channel_is_skipped(self):
        c, edits = self.account({}, broadcast=True)
        res = self.go(c)
        self.assertEqual(res["groups"], 0)
        self.assertFalse(edits)

    def test_turning_it_off(self):
        self.db.meta_set("anon:on", "1")
        c, edits = self.account({"me": SimpleNamespace(admin_rights=Rights(anonymous=True), rank=""),
                                 "amma_bot": SimpleNamespace(admin_rights=None, rank="")})
        res = self.go(c, want=False)
        self.assertEqual(res["changed"], 1)                                     # the member stays a member
        self.assertFalse(self.an.on())

    def test_needs_the_personal_account(self):
        with mock.patch.object(self.hub.tguser, "configured", return_value=False):
            with self.assertRaises(RuntimeError):
                run(self.an.apply(True))

    def test_the_rights_themselves(self):
        try:
            from telethon.tl.types import ChatAdminRights
        except ImportError:
            self.skipTest("telethon is not installed")
        old = ChatAdminRights(delete_messages=True, pin_messages=True)
        new = self.an._rights(old, True)
        self.assertTrue(new.anonymous and new.delete_messages and new.pin_messages)
        self.assertTrue(self.an._rights(None, True).other)


class SenderTests(Base):
    def test_noted_only_while_on(self):
        self.an.record(-100, 5, "bot")
        self.assertEqual(self.an.who(-100, 5), "")
        self.db.meta_set("anon:on", "1")
        self.an.record(-100, 5, "scan")
        self.assertEqual(self.an.who(-100, 5), "scan")

    def test_the_bot_and_its_helpers_are_noted(self):
        self.db.meta_set("anon:on", "1")
        vp = self.hub.vault_posts
        vp._note_sent(-100, "copyMessages", [{"message_id": 11}, {"message_id": 12}], 0)
        vp._note_sent(-100, "copyMessage", {"message_id": 13}, 777)
        vp._note_sent(-100, "editMessageCaption", {"message_id": 14}, 0)
        self.assertEqual([self.an.who(-100, i) for i in (11, 12, 13, 14)], ["bot", "bot", "helper:777", ""])

    def test_a_forward_is_noted_by_account(self):
        self.db.meta_set("anon:on", "1")
        t = self.hub.vault_posts.target("v")
        self.hub.dedupe.start = lambda: None
        u = type("UpdateMessageID", (), {"random_id": 7, "id": 501})()
        self.hub.vault_copy._arrived(t, [{"id": 1, "chat_id": -1001, "msg_id": 9}], [7], [""], SimpleNamespace(updates=[u]), "me")
        self.assertEqual(self.an.who(t["chat_id"], 501), "me")


class EditTests(Base):
    def msg(self, chat, out=False):
        return SimpleNamespace(id=900, sender_id=chat, out=out)

    def test_scan_account_queued(self):
        self.db.meta_set("anon:on", "1")
        chat = -100777
        self.an.record(chat, 900, "scan")
        dd = self.hub.dedupe
        self.assertTrue(run(dd._edit_caption(chat, self.msg(chat), "חדש", 55, None, None)))
        self.assertEqual(self.db.one("SELECT by_acct FROM vp_capfix")["by_acct"], "scan")

    def test_personal_account_edits_its_own(self):
        chat = -100777
        c = SimpleNamespace(edit_message=mock.AsyncMock())
        self.assertTrue(run(self.hub.dedupe._edit_caption(chat, self.msg(chat, out=True), "חדש", 55, c, "E")))
        c.edit_message.assert_awaited()

    def test_the_bot_or_its_helper_edits(self):
        self.db.meta_set("anon:on", "1")
        chat = -100777
        dd = self.hub.dedupe
        dd._pace_edit = mock.AsyncMock()
        helper = SimpleNamespace(call=mock.AsyncMock())
        self.hub.helpers = SimpleNamespace(client=lambda i: helper if i == 777 else None, ids=lambda: {777})
        self.an.record(chat, 900, "helper:777")
        self.assertTrue(run(dd._edit_caption(chat, self.msg(chat), "חדש", 55, None, None)))
        helper.call.assert_awaited()

    def test_unknown_tries_the_bot_then_the_helpers(self):
        chat = -100777
        dd = self.hub.dedupe
        dd._pace_edit = mock.AsyncMock()
        helper = SimpleNamespace(call=mock.AsyncMock())
        self.hub.helpers = SimpleNamespace(client=lambda i: helper, ids=lambda: {777})
        with mock.patch.object(self.hub.tg, "call", mock.AsyncMock(side_effect=TGError("editMessageCaption", "message can't be edited", 400))):
            self.assertTrue(run(dd._edit_caption(chat, self.msg(chat), "חדש", 55, None, None)))
        helper.call.assert_awaited()


class CrewTests(Base):
    def test_the_button(self):
        text, kb = self.hub.crew.screen()
        self.assertIn("crew:anon", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])
        self.db.meta_set("anon:on", "1")
        text, kb = self.hub.crew.screen()
        self.assertIn("crew:unanon", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])
        self.assertIn("🕶", text)

    def test_the_button_runs_it(self):
        with mock.patch.object(self.an, "apply", mock.AsyncMock(return_value={"changed": 3, "same": 0, "failed": [], "groups": 1})) as ap:
            run(self.hub.crew.callback(1, 7, "crew:anon", "cb", None))
        ap.assert_awaited()
        self.assertTrue(ap.await_args[0][0])

    def test_a_new_helper_is_anonymous_too(self):
        self.db.meta_set("anon:on", "1")
        crew = self.hub.crew
        crew.sleep = mock.AsyncMock()
        seen = []
        c = SimpleNamespace(get_input_entity=mock.AsyncMock(return_value="U"))

        async def call(req):
            seen.append(req)
        C = type("C", (), {"__call__": lambda s, req: call(req), "get_input_entity": c.get_input_entity})()
        with mock.patch.object(self.hub.tguser, "peer", mock.AsyncMock(return_value="P")), \
                mock.patch.object(crew, "_admin_request", side_effect=lambda ch, u, anon=False: ("admin", anon)):
            run(crew.add_to_storage(C, "helper_bot"))
        self.assertTrue(seen and all(r[1] for r in seen))


def targets(*keys):
    out = []
    for i, k in enumerate(keys):
        stream = k.endswith("!")
        k = k.rstrip("!")
        out.append({"key": k, "chat_id": -100 - i, "topics": {}, "layout": "stream" if stream else "group"})
    return out


class PlacesTests(Base):
    """2.50.0: the crew also arranges the adult and genre groups, one place at a time or all together."""

    def put_posts(self, tkey, n, layout=0):
        for i in range(n):
            self.db.x("INSERT INTO vp_posts(tkey, movie_id, chat_id, post_id, layout) VALUES(?,?,?,?,?)",
                      (tkey, 1000 + i, -5, 50 + i, layout))

    def test_each_place_on_the_screen(self):
        self.put_posts("v", 3)
        self.put_posts("a", 2)
        self.put_posts("m-77", 4, layout=2)
        with mock.patch.object(self.hub.vault_posts, "targets", return_value=targets("v", "a", "m-77", "c!")):
            text, kb = self.hub.crew.screen()
        data = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("crew:t:a", data)
        self.assertIn("crew:t:m", data)
        self.assertIn("crew:t:v", data)
        self.assertNotIn("crew:t:c", data)
        self.assertIn("🔞 מבוגרים: נשארו 2 מתוך 2", text)
        self.assertIn("🎭 ז'אנרים: 4 פוסטים מסודרים", text)
        self.assertIn("ערוץ", text)

    def test_one_place_only(self):
        self.put_posts("v", 3, layout=2)
        self.put_posts("a", 2, layout=2)
        with mock.patch.object(self.hub.vault_posts, "targets", return_value=targets("v", "a")):
            n = self.hub.crew.rebuild_all({"a"})
        self.assertEqual(n, 2)
        self.assertEqual(self.hub.crew.left("a")[0], 2)
        self.assertEqual(self.hub.crew.left("v")[0], 0)

    def test_the_place_button(self):
        with mock.patch.object(self.hub.crew, "rebuild_all", return_value=5) as rb, \
                mock.patch.object(self.hub.crew, "missing", return_value=False):
            run(self.hub.crew.callback(1, 7, "crew:t:m", "cb", None))
        self.assertEqual(rb.call_args[0][0], {"m"})
        self.assertIn("🎭 ז'אנרים: 5", self.hub.tg.sent[-1][1] if self.hub.tg.sent else "")

    def test_the_place_button_puts_the_helpers_there_first(self):
        with mock.patch.object(self.hub.crew, "rebuild_all", return_value=1), \
                mock.patch.object(self.hub.crew, "missing", return_value=True), \
                mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.crew, "join_all", mock.AsyncMock(return_value={"ok": 2, "failed": [], "helpers": 2,
                                                                                          "places": 1})) as ja:
            run(self.hub.crew.callback(1, 7, "crew:t:a", "cb", None))
        self.assertEqual(ja.await_args[0][0], {"a"})


class JoinTests(Base):
    def helpers(self, *names):
        rows = [{"bot_id": 900 + i, "username": n} for i, n in enumerate(names)]
        return mock.patch.object(self.hub.helpers, "rows", return_value=rows)

    def test_every_helper_into_every_place(self):
        crew = self.hub.crew
        got = []

        async def add(c, username, ts=None):
            got.append((username, [t["key"] for t in ts]))
            return len(ts), []
        self.hub.helpers._member[(900, -101)] = (0, False)
        with self.helpers("h1", "h2"), mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.tguser, "client", mock.AsyncMock(return_value="C")), \
                mock.patch.object(self.hub.vault_posts, "targets", return_value=targets("v", "a", "m-9")), \
                mock.patch.object(crew, "add_to_storage", side_effect=add):
            self.assertTrue(crew.missing())
            res = run(crew.join_all())
            self.assertFalse(crew.missing())
        self.assertEqual(got, [("h1", ["v", "a", "m-9"]), ("h2", ["v", "a", "m-9"])])
        self.assertEqual(res["ok"], 6)
        self.assertNotIn((900, -101), self.hub.helpers._member)

    def test_only_some_places(self):
        got = []

        async def add(c, username, ts=None):
            got.append([t["key"] for t in ts])
            return len(ts), []
        with self.helpers("h1"), mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.tguser, "client", mock.AsyncMock(return_value="C")), \
                mock.patch.object(self.hub.vault_posts, "targets", return_value=targets("v", "a", "m-9", "m-8")), \
                mock.patch.object(self.hub.crew, "add_to_storage", side_effect=add):
            run(self.hub.crew.join_all({"m"}))
        self.assertEqual(got, [["m-9", "m-8"]])

    def test_no_helpers_yet(self):
        from app.storage_crew import CrewError
        with self.helpers(), mock.patch.object(self.hub.tguser, "configured", return_value=True):
            with self.assertRaises(CrewError):
                run(self.hub.crew.join_all())

    def test_the_join_button_and_more_bots(self):
        with self.helpers("h1", "h2"):
            text, kb = self.hub.crew.screen()
        data = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        labels = [b["text"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("crew:join", data)
        self.assertIn("🤖 ליצור עוד 7 בוטים עוזרים", labels)
        with self.helpers(*[f"h{i}" for i in range(18)]):
            _t, kb = self.hub.crew.screen()
        self.assertIn("crew:make:2", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])
        with self.helpers(*[f"h{i}" for i in range(20)]):
            _t, kb = self.hub.crew.screen()
        self.assertFalse([b for row in kb["inline_keyboard"] for b in row if b["callback_data"].startswith("crew:make")])


class ForwardPlacesTests(Base):
    """2.50.0 fwd_all_places: the accounts forward straight into the adult and private groups, each title only where
    it belongs; the genre groups get copies from the main storage through the bots."""

    def ok(self):
        vc = self.hub.vault_copy
        return mock.patch.multiple(vc, scan_ok=mock.Mock(return_value=True), personal_ok=mock.Mock(return_value=True))

    def test_bulk_ok_by_place(self):
        vc = self.hub.vault_copy
        with self.ok():
            self.assertTrue(vc.bulk_ok({"key": "v", "layout": "group"}))
            self.assertTrue(vc.bulk_ok({"key": "a", "layout": "group"}))
            self.assertTrue(vc.bulk_ok({"key": "o", "layout": "group"}))
            self.assertFalse(vc.bulk_ok({"key": "m-5", "layout": "group"}))
            self.assertFalse(vc.bulk_ok({"key": "a", "layout": "stream"}))
            with mock.patch.object(features, "on", side_effect=lambda k: k != "fwd_all_places"):
                self.assertFalse(vc.bulk_ok({"key": "a", "layout": "group"}))
                self.assertTrue(vc.bulk_ok({"key": "v", "layout": "group"}))

    def test_waiting_in_by_what_the_place_wants(self):
        a, _ = add_title(self.db, "למבוגרים", file_row=False)
        b, _ = add_title(self.db, "רגיל", file_row=False)
        t = {"key": "a", "chat_id": -300, "topics": {}}
        with mock.patch.object(self.hub.vault_posts, "wants", side_effect=lambda tt, mid: mid == a):
            self.assertEqual(self.hub.vault_copy.waiting_in(t), [a])
        self.db.x("INSERT INTO vp_files(tkey, source_id, movie_id, post, msg_id, chat_id, added) SELECT 'a', id, movie_id, 1, 5, -300, 1 FROM movie_sources "
                  "WHERE movie_id=?", (a,))
        with mock.patch.object(self.hub.vault_posts, "wants", side_effect=lambda tt, mid: mid == a):
            self.assertEqual(self.hub.vault_copy.waiting_in(t), [])
        with mock.patch.object(self.hub.vault_posts, "wants", return_value=True):
            self.assertEqual(self.hub.vault_copy.waiting_in(t), [b])

    def test_run_places_forwards_into_adult_and_private(self):
        vc, posts = self.hub.vault_copy, self.hub.vault_posts
        calls = []

        async def place(tkey, mid, bridge=False, bulk=None):
            calls.append((tkey, mid, bridge, bulk))
            return 2
        with self.ok(), mock.patch.object(posts, "targets", return_value=targets("v", "a", "o", "m-3")), \
                mock.patch.object(vc, "waiting_in", side_effect=lambda t, n: [11] if t["key"] == "a" else [12]), \
                mock.patch.object(posts, "huge", return_value=False), mock.patch.object(posts, "place_title", side_effect=place):
            n = run(vc.run_places(10))
        self.assertEqual(n, 4)
        self.assertEqual(calls, [("a", 11, False, True), ("o", 12, False, True)])
        self.assertIn("4", vc.places_line())

    def test_a_post_when_only_an_account_can_bring_the_files(self):
        """Before 2.50.0 a title whose files only an account could forward got no post without the personal bridge."""
        mid, sids = add_title(self.db, "רק בקבוצה", file_row=False)
        vc, posts = self.hub.vault_copy, self.hub.vault_posts

        async def fwd(t, run_, thread, caps, acct=None):
            return [(x, 700 + k) for k, x in enumerate(run_)]
        with self.ok(), mock.patch.object(vc, "pick_account", return_value="scan"), \
                mock.patch.object(vc, "forward_run", side_effect=fwd):
            n = run(posts.place_title("v", mid, bridge=False, bulk=True))
        self.assertEqual(n, 1)
        self.assertTrue(self.db.one("SELECT 1 FROM vp_posts WHERE tkey='v' AND movie_id=?", (mid,)))

    def test_run_places_stops_when_paused(self):
        vc = self.hub.vault_copy
        vc.set_paused(True)
        self.assertEqual(run(vc.run_places(10)), 0)

    def test_the_scan_account_goes_into_adult_and_private(self):
        ss = self.hub.scansetup
        joined = []
        with mock.patch.object(ss, "ready", return_value=True), \
                mock.patch.object(self.hub.vault_posts, "targets", return_value=targets("v", "a", "o", "m-3", "c!")), \
                mock.patch.object(ss, "_in", mock.AsyncMock(side_effect=lambda chat: chat == -101)), \
                mock.patch.object(ss, "_may_post", mock.AsyncMock()), \
                mock.patch.object(self.hub.tg, "call", mock.AsyncMock(return_value={"invite_link": "https://t.me/+x"})), \
                mock.patch.object(ss, "su", return_value=SimpleNamespace(join=mock.AsyncMock(side_effect=lambda l: joined.append(l)))):
            res = run(ss.in_places(force=True))
        self.assertEqual(res, {"a": "ok", "o": "joined"})
        self.assertEqual(joined, ["https://t.me/+x"])


if __name__ == "__main__":
    unittest.main()
