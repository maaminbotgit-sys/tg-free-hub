"""2.47.0 /grouplinks: a link to every scanned group and channel - public by @name, private by an invite link when
there is one (given with /scanlink, or the chat's own link where the personal account is owner / admin), otherwise a
t.me/c/ link for members; looked-up results kept for 7 days; a long list also as a .txt file."""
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
from app import features  # noqa: E402
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class Personal:
    """The personal account: entities and permissions per chat, every request kept."""

    def __init__(self, ents, perms=None, invites=None):
        self.ents, self.perms, self.invites, self.reqs = ents, perms or {}, invites or {}, []

    async def get_entity(self, inp):
        return self.ents[inp[1]]

    async def get_permissions(self, ent, who):
        return self.perms.get(ent.id, SimpleNamespace(is_creator=False, is_admin=False, invite_users=False))

    async def __call__(self, req):
        self.reqs.append(req)
        link = self.invites.get(req[1].id)
        return SimpleNamespace(full_chat=SimpleNamespace(exported_invite=SimpleNamespace(link=link) if link else None))


class LinksTests(unittest.TestCase):
    def setUp(self):
        self.hub = hub_with_vault()
        self.db, self.gl = self.hub.db, self.hub.grouplinks
        self.p = mock.patch.object(self.gl, "_full_request", side_effect=lambda ent: ("full", ent))
        self.p.start()
        self.addCleanup(self.p.stop)

    def group(self, chat, title, username="", last=0):
        self.db.x("INSERT OR REPLACE INTO tg_groups(chat_id,title,username,last_id) VALUES(?,?,?,?)", (chat, title, username, last))

    def personal(self, acct):
        tgu = self.hub.tguser
        return [mock.patch.object(tgu, "configured", return_value=True),
                mock.patch.object(tgu, "client", mock.AsyncMock(return_value=acct)),
                mock.patch.object(tgu, "peer", mock.AsyncMock(side_effect=lambda chat: ("peer", chat)))]

    def collect(self, acct=None):
        ps = self.personal(acct) if acct is not None else [mock.patch.object(self.hub.tguser, "configured", return_value=False)]
        for p in ps:
            p.start()
        try:
            return {r["chat_id"]: r for r in run(self.gl.collect())}
        finally:
            for p in ps:
                p.stop()

    def test_public_by_name_private_for_members(self):
        self.group(-1001111, "Movies HD", "moviesHD")
        self.group(-1002222, "Secret films", "", last=345)
        got = self.collect()
        self.assertEqual(got[-1001111]["link"], "https://t.me/moviesHD")
        self.assertEqual(got[-1001111]["kind"], "public")
        self.assertEqual(got[-1002222]["link"], "https://t.me/c/2222/345")           # opens only for members
        self.assertEqual(got[-1002222]["kind"], "member")

    def test_a_link_given_with_scanlink(self):
        self.group(-1003333, "Given")
        self.db.x("INSERT INTO scan_links(link,state,chat_id,title) VALUES(?,?,?,?)", ("https://t.me/+Abc123def", "joined", -1003333, "Given"))
        self.assertEqual(self.collect()[-1003333]["link"], "https://t.me/+Abc123def")

    def test_the_chats_own_link_where_the_personal_account_is_admin(self):
        self.group(-1004444, "Mine")
        self.group(-1005555, "Not mine")
        ents = {-1004444: SimpleNamespace(id=4444, title="Mine", username=None),
                -1005555: SimpleNamespace(id=5555, title="Not mine", username=None)}
        acct = Personal(ents, perms={4444: SimpleNamespace(is_creator=True, is_admin=True, invite_users=True)},
                        invites={4444: "https://t.me/+OwnLink99"})
        got = self.collect(acct)
        self.assertEqual(got[-1004444]["link"], "https://t.me/+OwnLink99")
        self.assertEqual(got[-1004444]["kind"], "invite")
        self.assertEqual(got[-1005555]["kind"], "member")
        self.assertEqual(len(acct.reqs), 1)                                          # only where it may see the link

    def test_a_name_found_now(self):
        self.group(-1006666, "Renamed")
        acct = Personal({-1006666: SimpleNamespace(id=6666, title="Renamed", username="nowPublic")})
        self.assertEqual(self.collect(acct)[-1006666]["link"], "https://t.me/nowPublic")

    def test_kept_for_a_week(self):
        self.group(-1007777, "Mine")
        acct = Personal({-1007777: SimpleNamespace(id=7777, title="Mine", username=None)},
                        perms={7777: SimpleNamespace(is_creator=True, is_admin=True, invite_users=True)},
                        invites={7777: "https://t.me/+Kept1234"})
        self.collect(acct)
        again = Personal({})                                                         # would fail if asked again
        self.assertEqual(self.collect(again)[-1007777]["link"], "https://t.me/+Kept1234")
        self.assertEqual(again.reqs, [])

    def test_sources_without_a_scanned_group_row(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        self.assertIn(-1001, self.collect())

    def test_the_text(self):
        rows = [{"chat_id": -1001, "title": "A", "link": "https://t.me/a", "kind": "public"},
                {"chat_id": -1002, "title": "B", "link": "https://t.me/c/2/1", "kind": "member"}]
        text = self.gl.text(rows)
        self.assertIn("🔗 קישורים ל-2 הקבוצות", text)
        self.assertIn("🌐 A\nhttps://t.me/a", text)
        self.assertIn("/scanlink", text)

    def test_send_and_a_file_for_a_long_list(self):
        for i in range(60):
            self.group(-1009000 - i, f"Group {i}", f"group{i}x")
        self.hub.tg.send_document_bytes = mock.AsyncMock()
        with mock.patch.object(self.hub.tguser, "configured", return_value=False):
            n = run(self.gl.send(7))
        self.assertEqual(n, 60)
        sent = [(t, kw) for c, t, kw in self.hub.tg.sent if "t.me/group0x" in t]
        self.assertTrue(sent)
        self.assertTrue(all(kw.get("disable_web_page_preview") for t, kw in sent))
        self.hub.tg.send_document_bytes.assert_awaited()

    def test_command_and_buttons(self):
        import inspect

        from app import admin_ui, bot, groups_v232
        self.assertIn('"/grouplinks"', inspect.getsource(bot))
        self.assertIn("ad:glinks", inspect.getsource(admin_ui))
        self.assertIn("g2:glinks", inspect.getsource(groups_v232))
        from app.polling import ADMIN_COMMANDS
        self.assertIn("grouplinks", [c for c, _ in ADMIN_COMMANDS])

    def test_switch(self):
        from app import newdefaults
        self.assertEqual(newdefaults.V2470_NEW, ["group_links"])
        self.assertIn("group_links", features.LIVE)
        self.assertTrue(features.on("group_links"))


if __name__ == "__main__":
    unittest.main()
