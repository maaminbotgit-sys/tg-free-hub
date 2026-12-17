"""Wave 2 (2.8.0): user-control extensions. Each one does nothing while its switch is off."""
import os
import sys
import time
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.registry import Locked, RegistryError, Viewer  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

W2 = ("adv_uc_presets", "adv_uc_per_group", "adv_uc_request_access", "adv_uc_user_reset", "adv_uc_sync_devices",
      "adv_uc_limits", "adv_uc_preview_as_user", "adv_uc_usage_report", "adv_uc_forced_notices")


class Wave2Tests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.c = self.hub.core
        self.x, self.p, self.r = self.c.ucx, self.c.policy, self.c.reg
        self.p.set(1, master="on", per_surface={"app": "on", "bot": "on"})
        self.r.set_level(["credits_footer", "title_split_dual"], "hide", 1)
        self.r.set_level(["search_typo_tolerance"], "locked", 1)

    def on(self, *keys):
        self.r.set_many(list(keys), "on", 1, with_deps=True)

    def test_all_built_and_off_by_default(self):
        for k in W2:
            self.assertEqual(self.r.get(k)["build_status"], "built", k)
            self.assertEqual(self.r.state(k), "off", k)

    def test_presets_saved_and_back_to_before(self):
        with self.assertRaises(RegistryError):
            self.x.save_preset("שלי")                      # off: nothing
        self.on("adv_uc_presets")
        self.x.save_preset("שלי", 1)
        self.x.apply("locked", 1)
        self.assertEqual(self.r.get("credits_footer")["user_control"], "locked")
        self.x.apply("_before", 1)                          # "המצב שלפני הפריסט האחרון"
        self.assertEqual(self.r.get("credits_footer")["user_control"], "hide")
        self.x.apply("locked", 1)
        self.x.apply("שלי", 1)
        self.assertEqual(self.r.get("credits_footer")["user_control"], "hide")
        self.assertIn("שלי", [p["name"] for p in self.x.presets()])

    def test_groups_by_priority(self):
        self.on("adv_uc_per_group")
        self.x.set_group("kids", "locked", 50, "ילדים")
        self.x.set_group("testers", "free", 10, "בודקים")
        self.x.tag_user(5, "testers")
        self.assertEqual(self.p.level_of(5, "credits_footer"), "arrange")      # free
        self.assertEqual(self.p.level_of(5, "search_typo_tolerance"), "locked")  # locked stays locked
        self.x.tag_user(5, "kids")
        self.assertEqual(self.p.level_of(5, "credits_footer"), "locked")       # kids win (priority 50)
        with self.assertRaises(Locked):
            self.p.set_pref(5, "credits_footer", hidden=True, surface="app")
        self.assertEqual(self.p.level_of(6, "credits_footer"), "hide")         # others: the general policy
        self.r.set_state("adv_uc_per_group", "off", 1)
        self.assertEqual(self.p.level_of(5, "credits_footer"), "hide")

    def test_request_access_flow(self):
        self.assertEqual(self.x.requestable(5, "app"), [])
        self.on("adv_uc_request_access", "hide_keyboard")
        self.r.set_level(["hide_keyboard"], "locked", 1)        # suggested 🎛, locked by the admin -> may be asked
        keys = [i["key"] for i in self.x.requestable(5, "app")]
        self.assertIn("hide_keyboard", keys)
        self.assertNotIn("title_clean_extra", keys)              # suggested 🔒 (server idea): never offered
        self.assertNotIn("adv_uc_presets", keys)
        r = self.x.request(5, "hide_keyboard", "בבקשה")
        self.assertTrue(self.x.request(5, "hide_keyboard")["duplicate"])
        d = self.x.decide(r["id"], True, 1, "hide")
        self.assertEqual(d["status"], "approved")
        self.assertEqual(self.p.level_of(5, "hide_keyboard"), "hide")
        self.p.set_pref(5, "hide_keyboard", hidden=True, surface="app")
        self.assertFalse(self.p.effective(5, "hide_keyboard", "app"))
        self.assertEqual(self.p.level_of(6, "hide_keyboard"), "locked")
        self.assertTrue(self.x.decide(r["id"], False, 1)["already"])

    def test_reset_undo_10_seconds(self):
        self.p.set_pref(5, "credits_footer", hidden=True, surface="app")
        self.assertNotIn("undo_until", self.x.reset_with_undo(5))          # off: plain reset
        self.on("adv_uc_user_reset")
        self.p.set_pref(5, "credits_footer", hidden=True, surface="app")
        r = self.x.reset_with_undo(5)
        self.assertIn("undo_until", r)
        self.assertTrue(self.p.effective(5, "credits_footer", "app"))
        self.assertEqual(self.x.undo_reset(5)["restored"], 1)
        self.assertFalse(self.p.effective(5, "credits_footer", "app"))
        self.x.reset_with_undo(5)
        raw = self.hub.db.meta_get("uc:resetbk:5")
        self.hub.db.meta_set("uc:resetbk:5", raw.replace('"ts": ', '"ts": -100+'))  # not valid json -> use a real old ts
        import json
        bk = json.loads(raw)
        bk["ts"] -= 60
        self.hub.db.meta_set("uc:resetbk:5", json.dumps(bk))
        with self.assertRaises(RegistryError):
            self.x.undo_reset(5)

    def test_sync_newest_change_wins(self):
        self.on("adv_uc_sync_devices")
        now = time.time() * 1000
        self.p.set_pref(5, "credits_footer", hidden=True, surface="app", ts=now)
        res = self.p.set_pref(5, "credits_footer", hidden=False, surface="app", ts=now - 60_000)   # an older offline change
        self.assertTrue(res["stale"])
        self.assertFalse(self.p.effective(5, "credits_footer", "app"))
        self.p.set_pref(5, "credits_footer", hidden=False, surface="app", ts=now + 1000)
        self.assertTrue(self.p.effective(5, "credits_footer", "app"))

    def test_limits(self):
        self.on("adv_uc_limits")
        self.x.set_limits(max_hidden=1, pinned=["title_split_dual"])
        self.p.set_pref(5, "credits_footer", hidden=True, surface="app")
        with self.assertRaises(Locked):
            self.p.set_pref(5, "title_split_dual", hidden=True, surface="app")   # pinned
        self.assertEqual(self.p.level_of(5, "title_split_dual"), "locked")
        self.x.set_limits(pinned=[])
        with self.assertRaises(Locked):
            self.p.set_pref(5, "title_split_dual", hidden=True, surface="app")   # over the limit
        self.p.set_pref(5, "credits_footer", hidden=False, surface="app")
        self.p.set_pref(5, "title_split_dual", hidden=True, surface="app")

    def test_preview_dummy_with_group_is_read_only(self):
        self.on("adv_uc_preview_as_user", "adv_uc_per_group")
        self.x.set_group("kids", "locked", 5)
        r = self.x.preview(0, "app", "kids")
        self.assertTrue(r["read_only"] and r["dummy"])
        self.assertEqual(r["personal"], [])                 # kids: everything locked
        self.assertEqual(self.hub.db.q("SELECT * FROM user_tags WHERE user_id=-1"), [])   # nothing left behind
        from app import features
        from app.newdefaults import ALL_ON, NEW_ON          # 2.30.0+: waves 9 and 10, and 2.31.0's switches are on by default
        self.assertEqual(len([i for i in self.x.preview(0, "app")["personal"] if (i.get("key") if isinstance(i, dict) else i) not in features.EXISTING_ON | set(NEW_ON) | set(ALL_ON)]), 2)

    def test_report_is_anonymous(self):
        self.on("adv_uc_usage_report")
        for u in (5, 6):
            self.p.set_pref(u, "credits_footer", hidden=True, surface="app")
        rep = self.x.report()
        self.assertEqual(rep["top_hidden"][0]["count"], "<3")
        self.p.set_pref(7, "credits_footer", hidden=True, surface="app")
        rep = self.x.report()
        self.assertEqual(rep["top_hidden"][0]["count"], 3)
        self.assertNotIn("user_id", str(rep))

    def test_forced_notices_until_acknowledged(self):
        with self.assertRaises(RegistryError):
            self.x.add_notice("x")
        self.on("adv_uc_forced_notices")
        n = self.x.add_notice("תנאי השימוש עודכנו", 1)
        v = Viewer("app", 5)
        tag = self.c.etag(v)
        self.assertEqual(self.c.ui_manifest(v)["notices"][0]["id"], n["id"])
        self.x.ack(5, n["id"])
        self.assertNotEqual(tag, self.c.etag(v))
        self.assertEqual(self.c.ui_manifest(v)["notices"], [])
        self.assertEqual(len(self.c.ui_manifest(Viewer("app", 6))["notices"]), 1)


class Wave2BotTests(unittest.TestCase):
    def setUp(self):
        import asyncio
        from app.bot import Bot
        self.asyncio = asyncio
        self.hub = make_hub()
        self.bot = Bot(self.hub)
        c = self.hub.core
        c.policy.set(1, master="on", per_surface={"bot": "on"})
        c.reg.set_many(["adv_uc_request_access", "adv_uc_forced_notices", "adv_uc_user_reset", "hide_keyboard"], "on", 1,
                       with_deps=True)
        c.reg.set_level(["hide_keyboard"], "locked", 1)

    def tap(self, uid, data):
        self.asyncio.run(self.bot.on_callback({"id": "q", "from": {"id": uid}, "data": data,
                                               "message": {"message_id": 5, "chat": {"id": uid}}}))
        return [c for c in self.hub.tg.calls if c[0] == "answerCallbackQuery"][-1][1].get("text", "")

    def test_request_from_bot_and_admin_approves(self):
        self.assertEqual(self.tap(2, "my:ra:hide_keyboard"), "הבקשה נשלחה למנהל")
        rid = self.hub.core.ucx.requests()[0]["id"]
        self.assertTrue(any("בקשת שליטה" in t for _c, t, _k in self.hub.tg.sent))
        self.assertEqual(self.tap(1, f"uca:{rid}:y"), "אושר")
        self.assertTrue(any("המנהל אישר" in t for c, t, _k in self.hub.tg.sent if c == 2))

    def test_notice_shown_until_read(self):
        n = self.hub.core.ucx.add_notice("שימו לב", 1)
        self.asyncio.run(self.bot.on_message({"chat": {"id": 2, "type": "private"}, "from": {"id": 2, "first_name": "x"},
                                              "text": "/help", "message_id": 1}))
        self.assertTrue(any(t.startswith("📢 שימו לב") for _c, t, _k in self.hub.tg.sent))
        self.tap(2, f"ntc:{n['id']}")
        self.assertEqual(self.hub.core.ucx.pending_notices(2), [])

    def test_reset_asks_then_undo(self):
        p = self.hub.core.policy
        self.hub.core.reg.set_level(["credits_footer"], "hide", 1)
        p.set_pref(2, "credits_footer", hidden=True, surface="bot")
        self.tap(2, "my:reset")
        self.assertFalse(p.effective(2, "credits_footer", "bot"))     # only asked
        self.tap(2, "my:resetok")
        self.assertTrue(p.effective(2, "credits_footer", "bot"))
        self.tap(2, "my:undo")
        self.assertFalse(p.effective(2, "credits_footer", "bot"))


if __name__ == "__main__":
    unittest.main()
