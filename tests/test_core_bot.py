"""The core in the bot (2.7.0): /my, guards for switched-off ideas, the "/" menu from the registry, /feat flows."""
import asyncio
import os
import sys
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.registry import cmd, register_feature, surfaces as sf  # noqa: E402
from tests.test_features import make_hub  # noqa: E402


class CoreBotTests(unittest.TestCase):
    def setUp(self):
        from app.bot import Bot
        self.hub = make_hub()
        self.bot = Bot(self.hub)
        register_feature("kids_mode", bot=[cmd("kidz", "ילדים"), sf.callback("kz:")])

    def tearDown(self):
        sf._SPECS.pop("kids_mode", None)

    def texts(self):
        out = []
        for c in self.hub.tg.calls:
            if c[0] in ("sendMessage", "editMessageText"):
                out.append(c[1].get("text", ""))
        out += [t for _c, t, _k in self.hub.tg.sent]
        return "\n".join(out)

    def say(self, uid, text):
        asyncio.run(self.bot.on_message({"chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "x"},
                                         "text": text, "message_id": 1}))
        return self.texts()

    def tap(self, uid, data):
        asyncio.run(self.bot.on_callback({"id": "q", "from": {"id": uid}, "data": data,
                                          "message": {"message_id": 5, "chat": {"id": uid}}}))
        return [c for c in self.hub.tg.calls if c[0] == "answerCallbackQuery"][-1][1].get("text", "")

    def test_command_of_switched_off_idea(self):
        self.assertIn("התכונה כבויה כרגע", self.say(2, "/kidz"))

    def test_callback_of_switched_off_idea(self):
        self.assertEqual(self.tap(2, "kz:go"), "התכונה כבויה כרגע")
        self.assertTrue(any(c[0] == "editMessageReplyMarkup" for c in self.hub.tg.calls))

    def test_my_closed_then_open(self):
        self.assertIn("ההתאמה האישית כבויה", self.say(2, "/my"))
        pol = self.hub.core.policy
        pol.set(1, master="on", per_surface={"bot": "on"})
        self.hub.core.reg.set_level(["credits_footer"], "hide", 1)
        self.hub.core.reg.set_level(["title_split_dual"], "locked", 1)
        self.hub.tg.sent.clear()
        self.hub.tg.calls.clear()
        out = self.say(2, "/my")
        self.assertIn("ההתאמה שלי", out)
        self.assertEqual(self.tap(2, "my:t:credits_footer"), "הוסתר אצלך")
        self.assertFalse(pol.effective(2, "credits_footer", "bot"))
        self.assertTrue(pol.effective(3, "credits_footer", "bot"))
        self.assertIn("נעל", self.tap(2, "my:t:title_split_dual"))              # locked: refused on the server
        self.tap(2, "my:reset")
        self.assertTrue(pol.effective(2, "credits_footer", "bot"))

    def test_menu_from_registry(self):
        from app.polling import command_lists
        users, admins = command_lists(False, self.hub.core)
        self.assertNotIn("kidz", [c["command"] for c in users])
        self.hub.core.reg.set_state("kids_mode", "on", 1)
        users, admins = command_lists(False, self.hub.core)
        self.assertIn("kidz", [c["command"] for c in users])
        self.assertIn("feat", [c["command"] for c in admins])
        self.assertLessEqual(len(admins), 100)

    def test_feat_needs_deps_flow_and_undo(self):
        reg = self.hub.core.reg
        reg.get("kids_mode")["requires"] = ["daily_dl_limit"]
        self.tap(1, "ad:fs:kids_mode:on")
        self.assertFalse(reg.is_on("kids_mode"))
        self.assertIn("צריך להפעיל גם", self.texts())
        self.tap(1, "ad:fs:kids_mode:ondeps")
        self.assertTrue(reg.is_on("kids_mode"))
        batch = reg.audit(1)[0]["batch"]
        self.tap(1, f"ad:fu:{batch}")
        self.assertEqual(reg.state("kids_mode"), "off")
        reg.get("kids_mode")["requires"] = []

    def test_change_schedules_menu_refresh(self):
        async def go():
            self.hub.core.reg.set_state("kids_mode", "on", 1)
            self.assertTrue(self.hub._cmd_refresh_pending)
            await asyncio.sleep(2.2)
        asyncio.run(go())
        self.assertTrue(any(c[0] == "setMyCommands" for c in self.hub.tg.calls))


if __name__ == "__main__":
    unittest.main()
