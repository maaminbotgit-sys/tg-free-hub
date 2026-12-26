"""2.46.0: both accounts forward straight into the storage (taking turns, each by its own pause and ceiling); the scan
account follows every scanned group and channel, sends join requests where approval is needed, takes invite links with
/scanlink, and starts forwarding within 2 minutes of being approved."""
import asyncio
import json
import os
import sys
import time
import types
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import features  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402
from tests.test_v240 import MB, TG2, FakeAccount, Fast, bare_title, source  # noqa: E402

_real_on = features.on


def run(c):
    return asyncio.run(c)


def answer(req):
    ups = []
    for i, r in enumerate(req.random_id):
        u = type("UpdateMessageID", (), {})()
        u.random_id, u.id = r, 7000 + i
        ups.append(u)
    return SimpleNamespace(updates=ups)


# ================================================================================================ both accounts forward
class BothAccountsTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.hub.tg = TG2()
        self.db, self.vp, self.vc, self.sp = self.hub.db, self.hub.vault_posts, self.hub.vault_copy, self.hub.speed
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})
        self.scan = FakeAccount(uid=555)
        self.me = FakeAccount(uid=100)
        self.scan.answer = self.me.answer = answer
        self.hub.g2.scan_user = self.scan
        self.hub.tguser = self.me
        self.sp.set_preset("max")
        self.sp.db.meta_set("speed:ramp", json.dumps({"batch": 20, "pause": 0, "ok": 0}))
        self.vc._forward_request = staticmethod(lambda **kw: SimpleNamespace(**kw))
        self.hub.dedupe.sleep = mock.AsyncMock()                         # the editing pace is not what is tested here
        p = mock.patch.object(features, "on", side_effect=lambda k: True if k in ("scan_account", "vault_bulk_forward") else _real_on(k))
        p.start()
        self.addCleanup(p.stop)

    def test_both_may_forward_and_take_turns(self):
        self.hub.scansetup._mark(-1001, "in")
        self.assertEqual(self.vc.accounts_for(-1001), ["scan", "me"])
        self.assertEqual(self.vc.pick_account(-1001), "scan")                # a tie: the scan account
        self.vc.__dict__.setdefault("_last_fwd", {})["scan"] = time.monotonic()
        with mock.patch.object(self.vc, "_pause", side_effect=lambda a: 30.0):
            self.assertEqual(self.vc.pick_account(-1001), "me")             # it waits: the personal account goes

    def test_a_group_the_scan_account_is_not_in_goes_to_the_personal_one(self):
        self.hub.scansetup._mark(-1001, "private")
        self.assertEqual(self.vc.accounts_for(-1001), ["me"])

    def test_the_personal_account_forwards_and_writes_its_captions(self):
        self.hub.scansetup._mark(-1001, "private")                           # only the personal account is there
        mid = bare_title(self.db, "Two", "series")
        for e in (1, 2):
            source(self.db, mid, f"Two.S01E0{e}.mkv", (400 + e) * MB, season=1, episode=e, file_row=False, msg=200 + e)
        n = run(self.vp.place_title("v", mid, bridge=True))
        self.assertEqual(n, 2)
        self.assertEqual(self.me.requests[-1].id, [201, 202])
        self.assertFalse(self.scan.requests)
        self.assertEqual(self.vc.p_used_today(), 2)
        self.assertTrue({r["by_acct"] for r in self.db.q("SELECT * FROM vp_capfix")} <= {"me"})
        run(self.hub.dedupe.run_capfix())
        self.assertEqual(len(self.me.edited), 2)                             # only the sender can edit it
        self.assertFalse(self.scan.edited)

    def test_a_restriction_stops_only_the_personal_account(self):
        def flood(req):
            raise type("PeerFloodError", (Exception,), {})("PEER_FLOOD")
        self.me.answer = flood
        self.hub.scansetup._mark(-1001, "private")
        t = self.vp.target("v")
        self.assertIsNone(run(self.vc.forward_run(t, [{"id": 1, "chat_id": -1001, "msg_id": 5}], 10, ["c"], acct="me")))
        self.assertFalse(self.vc.personal_ok())
        self.assertFalse(self.sp.halted())                                   # the scan account goes on
        self.assertTrue(self.vc.scan_ok())

    def test_a_flood_wait_pauses_only_the_personal_account(self):
        class FloodWaitError(Exception):
            seconds = 120
        self.me.answer = lambda req: (_ for _ in ()).throw(FloodWaitError("wait"))
        t = self.vp.target("v")
        run(self.vc.forward_run(t, [{"id": 1, "chat_id": -1001, "msg_id": 5}], 10, ["c"], acct="me"))
        self.assertFalse(self.vc.personal_ok())
        self.assertEqual(self.sp.ramp()["batch"], 20)                        # the scan account's pace untouched

    def test_never_at_slow_and_its_own_ceiling(self):
        self.sp.set_preset("slow")
        self.assertFalse(self.vc.personal_ok())
        self.sp.set_preset("fast")
        self.db.meta_set(f"pfwd:{self.vc._day()}", "3000")
        self.assertFalse(self.vc.personal_ok())

    def test_the_personal_batch_is_smaller(self):
        self.assertEqual(self.vc.batch_for("me"), 20)

    def test_the_status_shows_both(self):
        self.db.meta_set(f"pfwd:{self.vc._day()}", "12")
        text = self.vc.status_text()
        self.assertIn("👤 החשבון האישי ישר למחסן היום: 12 מתוך 3,000", text)
        self.assertIn("🚀 חשבון הסריקה ישר למחסן היום", text)


# ================================================================================================ following every chat
class Client:
    def __init__(self):
        self.reqs = []
        self.dialogs = []
        self.invites = {}

    async def get_permissions(self, ent, who):
        return SimpleNamespace(has_left=False, is_banned=False)

    async def get_input_entity(self, x):
        return ("by-name", x)

    async def iter_dialogs(self, limit=None):
        for d in self.dialogs:
            yield d

    async def __call__(self, req):
        self.reqs.append(req)
        return self.invites.get(req[1])


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.hub = hub_with_vault()
        self.db, self.ss = self.hub.db, self.hub.scansetup
        self.su = self.hub.g2.scan_user
        self.c = Client()
        self.inside: set[int] = set()

        async def peer(chat):
            if chat not in self.inside:
                raise ValueError("not in")
            return ("peer", chat)
        for p in (mock.patch.object(self.su, "configured", return_value=True),
                  mock.patch.object(self.su, "client", mock.AsyncMock(return_value=self.c)),
                  mock.patch.object(self.su, "peer", side_effect=peer),
                  mock.patch.object(self.ss, "_check_request", side_effect=lambda h: ("check", h))):
            p.start()
            self.addCleanup(p.stop)
        self.told = []
        self.hub.perf._say = mock.AsyncMock(side_effect=lambda t: self.told.append(t))

    def group(self, chat, title):
        self.db.x("INSERT OR REPLACE INTO tg_groups(chat_id,title) VALUES(?,?)", (chat, title))

    def test_every_scanned_chat_also_without_files_waiting(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.group(-1005, "Quiet group")
        self.assertEqual(self.ss.candidates(), [-1001, -1005])               # files waiting first

    def test_a_chat_that_approves_gets_a_request(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        tgu = self.hub.tguser
        from app.tguser.manager import TgUserError
        err = TgUserError("נשלחה בקשת הצטרפות")
        err.__cause__ = type("InviteRequestSentError", (Exception,), {})()
        with mock.patch.object(tgu, "configured", return_value=True), mock.patch.object(tgu, "client", mock.AsyncMock(return_value=self.c)), \
                mock.patch.object(tgu, "peer", mock.AsyncMock(return_value="E")), \
                mock.patch.object(self.c, "get_entity", mock.AsyncMock(return_value=SimpleNamespace(username="approveMe")), create=True), \
                mock.patch.object(self.su, "join", mock.AsyncMock(side_effect=err)):
            self.assertEqual(run(self.ss.follow(-1001)), "requested")
        self.assertEqual(self.ss.state(-1001), "requested")
        self.assertEqual(self.ss.candidates(), [])                           # not asked again
        self.assertEqual(self.ss.counts()["requested"], 1)

    def test_approval_is_seen_and_forwarding_starts(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.ss._mark(-1001, "requested", name="approveMe")
        vc = self.hub.vault_copy
        vc.skip_chat(-1001)
        self.assertFalse(vc.can_forward_from(-1001))
        self.c.dialogs = [SimpleNamespace(id=-1001, name="Movies HD"), SimpleNamespace(id=-7777, name="not a source")]
        with mock.patch.object(vc, "wake") as wake:
            self.assertEqual(run(self.ss.watch()), 1)
        self.assertEqual(self.ss.state(-1001), "in")
        self.assertTrue(vc.can_forward_from(-1001))                          # from now on
        wake.assert_called()
        self.assertTrue(any("Movies HD" in t for t in self.told))

    def test_joins_by_the_name_kept_at_scan_time(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.db.x("INSERT OR REPLACE INTO tg_groups(chat_id,title,username) VALUES(?,?,?)", (-1001, "Movies", "moviesHD"))

        async def join(link):
            self.inside.add(-1001)
            return -1001, "Movies"
        with mock.patch.object(self.hub.tguser, "configured", return_value=False), \
                mock.patch.object(self.su, "join", side_effect=join) as j:
            self.assertEqual(run(self.ss.follow(-1001)), "joined")        # no personal account needed
        self.assertEqual(j.call_args[0][0], "https://t.me/moviesHD")

    def test_found_by_its_name_after_a_restart(self):
        self.ss._mark(-1001, "requested", name="approveMe")
        self.assertTrue(run(self.ss._in(-1001)))                             # not in the list of chats: by @name

    def test_links(self):
        n = self.ss.add_links("קישורים:\nhttps://t.me/+AbCdEf123\nt.me/joinchat/XyZ12345 וגם https://t.me/+AbCdEf123")
        self.assertEqual(n, 2)
        with mock.patch.object(self.su, "join", mock.AsyncMock(return_value=(-1009001, "Private movies"))):
            self.assertEqual(run(self.ss.link_next()), "joined")
        self.assertEqual(self.ss.state(-1009001), "in")
        self.assertTrue(any("Private movies" in t for t in self.told))

    def test_a_link_that_needs_approval(self):
        from app.tguser.manager import TgUserError
        self.ss.add_links("https://t.me/+WaitForMe1")
        with mock.patch.object(self.su, "join", mock.AsyncMock(side_effect=TgUserError("נשלחה בקשת הצטרפות. אחרי שמנהל הקבוצה יאשר"))):
            self.assertEqual(run(self.ss.link_next()), "requested")
        chat = SimpleNamespace(id=4242, title="Approved one")
        self.c.invites["WaitForMe1"] = type("ChatInviteAlready", (), {"chat": chat})()
        with mock.patch("telethon.utils.get_peer_id", side_effect=lambda c: -1004242, create=True) if _has_telethon() else _nop():
            run(self.ss.watch())
        row = self.db.one("SELECT state FROM scan_links WHERE link='https://t.me/+WaitForMe1'")
        self.assertEqual(row["state"], "joined")

    def test_the_command(self):
        from app.groups_v232 import GroupsUI
        bot = SimpleNamespace(_send=mock.AsyncMock())
        ui = GroupsUI(self.hub, bot)
        run(ui.command(1, 7, "/scanlink", "https://t.me/+AbCdEf123 https://t.me/moviesHD"))
        self.assertIn("2 קישורים", bot._send.call_args[0][1])

    def test_switch(self):
        from app import newdefaults
        self.assertEqual(newdefaults.V2460_NEW, ["personal_forward"])
        self.assertIn("personal_forward", features.LIVE)
        self.assertTrue(features.on("personal_forward"))
        self.assertEqual(features.cfg("scan_follow", "per_day"), 25)


def _has_telethon() -> bool:
    try:
        import telethon.utils  # noqa: F401
        return True
    except ImportError:
        return False


class _nop:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_ = (types, add_title)

if __name__ == "__main__":
    unittest.main()
