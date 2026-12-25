"""2.45.0: the bot joins source channels too (as the smallest admin there is), the scan account is connected from the
bot (/scanlogin) and gets by itself into the storage and the sources (scan_follow), and 📣 says how long the rest takes."""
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
from app.telegram import TGError  # noqa: E402
from tests.test_v234 import add_title  # noqa: E402
from tests.test_v2440 import Base  # noqa: E402


def run(c):
    return asyncio.run(c)


def perms(**kw):
    base = {"is_banned": False, "has_left": False, "is_admin": False, "is_creator": False, "invite_users": False, "add_admins": False}
    base.update(kw)
    return types.SimpleNamespace(**base)


class Client:
    """A Telethon client stand-in: permissions per chat, every request kept."""

    def __init__(self, p=None, me=None, fail=None):
        self.p = p or perms()
        self.me = me or types.SimpleNamespace(id=500, username="scanacc", phone="972500000000", first_name="Scan", last_name="")
        self.reqs = []
        self.fail = fail

    async def get_permissions(self, ent, who):
        return self.p

    async def get_entity(self, x):
        return getattr(x, "full", x)

    async def get_input_entity(self, x):
        return ("user", x)

    async def get_me(self):
        return self.me

    async def __call__(self, req):
        self.reqs.append(req)
        if self.fail:
            raise self.fail
        return True


# ================================================================================================ the bot into channels
class ChannelTests(Base):
    def channel(self, p):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.db.x("UPDATE movie_sources SET file_row=0")
        su = self.hub.g2.scan_user
        c = Client(p)
        inp = types.SimpleNamespace(full=types.SimpleNamespace(broadcast=True, megagroup=False))

        async def call(req):
            c.reqs.append(req)
            self.tg.in_groups.add(-1001)
            return True
        c.__call__ = call
        return su, c, inp

    def go(self, su, c, inp):
        with mock.patch.object(su, "configured", return_value=True), mock.patch.object(su, "client", mock.AsyncMock(return_value=c)), \
                mock.patch.object(su, "peer", mock.AsyncMock(return_value=inp)), \
                mock.patch.object(type(c), "__call__", lambda self_, req: c.__dict__["__call__"](req)), \
                mock.patch.object(self.bj, "_admin_request", side_effect=lambda ch, u: ("admin", ch, u)), \
                mock.patch.object(self.bj, "_invite_request", side_effect=lambda ch, u: ("invite", ch, u)):
            return run(self.bj.round())

    def test_a_channel_where_the_scan_account_may_add_admins(self):
        su, c, inp = self.channel(perms(is_admin=True, add_admins=True))
        r = self.go(su, c, inp)
        self.assertEqual(r["joined"], 1)
        self.assertEqual(c.reqs[0][0], "admin")                              # a bot comes into a channel only as an admin
        self.assertTrue(self.bj.member(-1001))

    def test_a_channel_it_owns(self):
        su, c, inp = self.channel(perms(is_creator=True))
        self.assertEqual(run(self.bj.may_add(c, inp.full)), "admin")

    def test_not_a_channel_where_it_is_only_a_subscriber(self):
        su, c, inp = self.channel(perms())
        r = self.go(su, c, inp)
        self.assertEqual(r["refused"], 1)
        self.assertEqual(c.reqs, [])

    def test_the_smallest_admin_right(self):
        try:
            from telethon.tl.types import ChatAdminRights  # noqa: F401
        except ImportError:
            self.skipTest("telethon is not installed")
        req = self.bj._admin_request("CH", "BOT")
        rights = req.admin_rights
        self.assertTrue(rights.other)
        for k in ("post_messages", "edit_messages", "delete_messages", "ban_users", "invite_users", "add_admins", "change_info"):
            self.assertFalse(getattr(rights, k), k)

    def test_a_group_still_by_invite(self):
        c = Client(perms())
        grp = types.SimpleNamespace(megagroup=True, default_banned_rights=types.SimpleNamespace(invite_users=False))
        self.assertEqual(run(self.bj.may_add(c, grp)), "invite")

    def test_not_in_yet_is_not_a_refusal(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        su = self.hub.g2.scan_user
        with mock.patch.object(su, "configured", return_value=True), mock.patch.object(su, "client", mock.AsyncMock(return_value=Client())), \
                mock.patch.object(su, "peer", mock.AsyncMock(side_effect=ValueError("not in"))):
            self.assertEqual(run(self.bj.join(-1001)), "notin")
        self.assertEqual(self.bj.waiting_groups(), [])                       # tomorrow again, not in 30 days
        self.db.x("UPDATE bot_groups SET checked=?", (time.time() - 90000,))
        self.assertEqual(self.bj.waiting_groups(), [-1001])

    def test_added_by_hand(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        upd = {"chat": {"id": -1001, "type": "channel"}, "new_chat_member": {"status": "administrator"}}
        self.assertTrue(self.bj.on_my_chat_member(upd))
        self.assertTrue(self.bj.member(-1001))
        self.assertFalse(self.bj.on_my_chat_member({"chat": {"id": -1777}, "new_chat_member": {"status": "member"}}))

    def test_one_missing_file_does_not_throw_the_bot_out(self):
        mid, _ = add_title(self.db, "Film", "movie", ((0, 0),))
        self.db.x("UPDATE movie_sources SET file_row=0")
        self.tg.in_groups.add(-1001)
        run(self.bj.check(-1001))
        real = self.tg.call

        async def call(method, **p):
            if method == "copyMessage" and p.get("from_chat_id") == -1001:
                raise TGError(method, "Bad Request: message to copy not found", 400)
            return await real(method, **p)
        self.tg.call = call
        run(self.vp.place_title("v", mid))
        self.assertTrue(self.bj.member(-1001))

    def test_a_failed_copy_is_checked_again_soon(self):
        self.tg.in_groups.add(-1001)
        self.bj.gone(-1001)
        self.db.x("UPDATE bot_groups SET checked=?", (time.time() - 700,))
        run(self.bj.recheck())
        self.assertTrue(self.bj.member(-1001))


# ================================================================================================ /scanlogin
class LoginTests(Base):
    def remote(self):
        from app.remote import Remote
        bot = types.SimpleNamespace(_send=mock.AsyncMock(), pending={}, main_keyboard=lambda a: {}, tg=self.tg)
        return Remote(self.hub, bot), bot

    def client(self, uid):
        c = Client(me=types.SimpleNamespace(id=uid, username="", phone="9725", first_name="Second", last_name=""))
        c.session = types.SimpleNamespace(save=lambda: "S" * 60)
        c.log_out = mock.AsyncMock()
        return c

    def test_scan_account_is_saved_as_the_scan_account(self):
        r, bot = self.remote()
        r.login[1] = {"step": "code", "chat": 7, "t": time.time(), "digits": "", "msg": 0, "target": "scan", "client": self.client(900)}
        ss = self.hub.scansetup
        with mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.tguser, "status", mock.AsyncMock(return_value={"connected": True, "id": 100})), \
                mock.patch.object(ss, "after_login", mock.AsyncMock()), \
                mock.patch.object(self.hub.tguser, "set_session", side_effect=AssertionError("not the personal one")):
            async def go():
                await r._finish(1, 7)
                await asyncio.sleep(0)
            run(go())
        self.assertEqual(self.hub.g2.scan_user.session_string(), "S" * 60)
        self.assertIn("חשבון הסריקה חובר", bot._send.call_args[0][1])

    def test_never_the_personal_account(self):
        r, bot = self.remote()
        c = self.client(100)
        r.login[1] = {"step": "code", "chat": 7, "t": time.time(), "digits": "", "msg": 0, "target": "scan", "client": c}
        with mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.tguser, "status", mock.AsyncMock(return_value={"connected": True, "id": 100})):
            run(r._finish(1, 7))
        self.assertEqual(self.hub.g2.scan_user.session_string(), "")
        c.log_out.assert_awaited()                                           # only that new login is removed
        self.assertIn("החשבון האישי", bot._send.call_args[0][1])

    def test_no_send_my_number_button(self):
        r, bot = self.remote()
        run(r.login_start(1, 7, target="scan"))
        kb = bot._send.call_args[1]["reply_markup"]["keyboard"]
        self.assertFalse(any(b.get("request_contact") for row in kb for b in row))


# ================================================================================================ scan_follow
class FollowTests(Base):
    def setUp(self):
        super().setUp()
        self.ss = self.hub.scansetup
        self.su = self.hub.g2.scan_user
        self.tgu = self.hub.tguser
        self.scan = Client()
        self.mine = Client()
        self.inside: set[int] = set()

        async def peer(chat):
            if chat not in self.inside:
                raise ValueError("not in")
            return ("peer", chat)
        self.patches = [mock.patch.object(self.su, "configured", return_value=True),
                        mock.patch.object(self.su, "client", mock.AsyncMock(return_value=self.scan)),
                        mock.patch.object(self.su, "peer", side_effect=peer),
                        mock.patch.object(self.tgu, "configured", return_value=True),
                        mock.patch.object(self.tgu, "client", mock.AsyncMock(return_value=self.mine)),
                        mock.patch.object(self.tgu, "peer", mock.AsyncMock(side_effect=lambda chat: ("mine", chat)))]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def ent(self, **kw):
        self.mine.get_entity = mock.AsyncMock(return_value=types.SimpleNamespace(**kw))

    def test_public_joins_by_its_name(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.ent(username="moviesHD", broadcast=True)

        async def join(link):
            self.inside.add(-1001)
            return -1001, "Movies"
        with mock.patch.object(self.su, "join", side_effect=join) as j:
            r = run(self.ss.round())
        self.assertEqual(r["joined"], 1)
        self.assertEqual(j.call_args[0][0], "https://t.me/moviesHD")
        self.assertIn(self.ss.state(-1001), ("in", "joined"))
        self.assertEqual(self.ss.candidates(), [])

    def test_private_the_personal_account_adds_it(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.ent(username=None, megagroup=True, default_banned_rights=types.SimpleNamespace(invite_users=False))

        async def call(req):
            self.mine.reqs.append(req)
            self.inside.add(-1001)
            return True
        self.mine.__dict__["call"] = call
        with mock.patch.object(type(self.mine), "__call__", lambda self_, req: self_.__dict__["call"](req)), \
                mock.patch("app.bot_join.BotJoin._invite_request", side_effect=lambda ch, u: ("invite", ch, u)):
            self.assertEqual(run(self.ss.follow(-1001)), "joined")
        self.assertEqual(self.mine.reqs[0][2], ("user", "scanacc"))         # found by its @name
        self.assertEqual(self.ss.today("priv"), 1)

    def test_private_channel_needs_a_link(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.ent(username=None, broadcast=True)
        self.assertEqual(run(self.ss.follow(-1001)), "private")
        self.assertEqual(self.mine.reqs, [])
        self.assertEqual(self.ss.counts()["private"], 1)

    def test_private_adds_can_be_turned_off(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.ent(username=None, megagroup=True, default_banned_rights=None)
        with mock.patch("app.features.cfg", side_effect=lambda f, k, d=None: 0 if k == "private_per_day" else d):
            self.assertEqual(run(self.ss.follow(-1001)), "private")
        self.assertEqual(self.mine.reqs, [])

    def test_already_in(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.inside.add(-1001)
        self.assertEqual(run(self.ss.follow(-1001)), "in")

    def test_where_the_bot_copies_by_itself_last(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        add_title(self.db, "Other", "movie", ((0, 0),), chat=-1002)
        self.bj._set(-1001, True)
        self.assertEqual(self.ss.candidates(), [-1002, -1001])

    def test_restriction_stops_it(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.ent(username="moviesHD")
        with mock.patch.object(self.su, "join", mock.AsyncMock(side_effect=type("PeerFloodError", (Exception,), {})("PEER_FLOOD"))):
            self.assertEqual(run(self.ss.follow(-1001)), "stop")
        self.assertTrue(self.ss.stopped("scan"))
        self.assertEqual(run(self.ss.round())["joined"], 0)

    def test_a_lost_one_is_tried_again(self):
        self.ss._mark(-1001, "joined")
        self.ss.lost(-1001)
        self.assertEqual(self.ss.state(-1001), "")

    def test_into_the_storage_with_a_link_from_the_bot(self):
        vault = self.hub.vault_posts.target("v")["chat_id"]
        real = self.tg.call

        async def call(method, **p):
            if method == "createChatInviteLink":
                self.tg.calls.append((method, p))
                return {"invite_link": "https://t.me/+abcdef"}
            if method == "getChat":
                return {"type": "channel"}
            if method == "getChatMember":
                return {"status": "member"}
            return await real(method, **p)
        self.tg.call = call

        async def join(link):
            self.inside.add(vault)
            return vault, "מחסן"
        with mock.patch.object(self.su, "join", side_effect=join):
            self.assertEqual(run(self.ss.in_vault()), "joined")
        link = [p for m, p in self.tg.calls if m == "createChatInviteLink"][0]
        self.assertEqual(link["member_limit"], 1)                            # a link for one person
        promo = [p for m, p in self.tg.calls if m == "promoteChatMember"]
        self.assertEqual(promo[0]["user_id"], 500)
        self.assertEqual({k for k in promo[0] if k.startswith("can_")}, {"can_post_messages"})
        self.assertEqual(run(self.ss.in_vault()), "ok")                      # once a day

    def test_a_group_storage_where_members_send(self):
        vault = self.hub.vault_posts.target("v")["chat_id"]
        self.inside.add(vault)
        run(self.ss.in_vault())
        self.assertFalse([m for m, p in self.tg.calls if m == "promoteChatMember"])


# ================================================================================================ how long it takes
class EtaTests(Base):
    def test_days_left_at_the_real_pace(self):
        vc = self.hub.vault_copy
        with mock.patch.object(vc, "placed_since", side_effect=lambda s: 1000 if s == 86400 else 125):
            line = vc.eta_line(5000)
        self.assertIn("5,000 קבצים ממתינים", line)
        self.assertIn("עוד בערך 5 ימים", line)
        self.assertNotIn("3 השעות", line)                                     # the same pace

    def test_a_new_faster_pace_is_shown_too(self):
        vc = self.hub.vault_copy
        with mock.patch.object(vc, "placed_since", side_effect=lambda s: 1000 if s == 86400 else 1000):
            line = vc.eta_line(4000)
        self.assertIn("בקצב של 3 השעות האחרונות: עוד בערך 12 שעות", line)

    def test_nothing_moved(self):
        self.assertIn("אין עדיין הערכה", self.hub.vault_copy.eta_line(10))
        self.assertEqual(self.hub.vault_copy.eta_line(0), "")

    def test_in_the_status(self):
        add_title(self.db, "Film", "movie", ((0, 0), (0, 1)))
        vc = self.hub.vault_copy
        self.assertEqual(vc.waiting(fresh=True)["files"], 2)
        self.assertIn("⏱", vc.status_text())


# ================================================================================================ the screen and the switch
class ScreenTests(Base):
    def test_screen_shows_how_to_connect(self):
        from app.groups_v232 import GroupsUI
        bot = types.SimpleNamespace(_send=mock.AsyncMock())
        ui = GroupsUI(self.hub, bot)
        run(ui.account_screen(7))
        text, kw = bot._send.call_args[0][1], bot._send.call_args[1]
        self.assertIn("/scanlogin", text)
        self.assertEqual(kw["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "g2:slog")

    def test_switch(self):
        from app import features, newdefaults
        self.assertEqual(newdefaults.V2450_NEW, ["scan_follow"])
        self.assertIn("scan_follow", features.LIVE)
        self.assertTrue(features.on("scan_follow"))
        self.assertEqual(features.cfg("scan_follow", "private_per_day"), 10)


if __name__ == "__main__":
    unittest.main()
