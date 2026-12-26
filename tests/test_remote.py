"""In-bot account login, runtime settings, users, logs/diag and restart."""
import asyncio
import logging
import os
import sys
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.bot import Bot  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import DB  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.ai.router import AIRouter  # noqa: E402
from app.remote import redact  # noqa: E402
from tests.test_core import FakeClient, FakeTG  # noqa: E402

SESSION = "1" + "A" * 120
HASH = "0123456789abcdef0123456789abcdef"


def run(c):
    return asyncio.run(c)


class Boom(Exception):
    pass


def err(name, **attrs):
    e = type(name, (Exception,), {})()
    for k, v in attrs.items():
        setattr(e, k, v)
    return e


class FakeLoginClient:
    """Mimics the parts of Telethon used by the login flow."""
    instances = []

    def __init__(self, need_password=False, wrong_codes=0, expired=False):
        self.need_password, self.wrong_codes, self.expired = need_password, wrong_codes, expired
        self.connected = self.out = False
        self.codes_sent = 0
        self.signed = []
        self.session = type("S", (), {"save": staticmethod(lambda: SESSION)})()
        FakeLoginClient.instances.append(self)

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def is_user_authorized(self):
        return True

    async def get_me(self):
        return type("Me", (), {"first_name": "דנה", "last_name": "", "username": "dana", "id": 7})()

    async def send_code_request(self, phone):
        self.codes_sent += 1
        self.phone = phone
        return type("Sent", (), {"phone_code_hash": f"h{self.codes_sent}"})()

    async def sign_in(self, phone=None, code=None, phone_code_hash=None, password=None):
        self.signed.append((phone, code, phone_code_hash, password))
        if password is not None:
            if password != "pw123":
                raise err("PasswordHashInvalidError")
            return
        if self.expired:
            self.expired = False
            raise err("PhoneCodeExpiredError")
        if self.wrong_codes:
            self.wrong_codes -= 1
            raise err("PhoneCodeInvalidError")
        if self.need_password:
            raise err("SessionPasswordNeededError")

    async def log_out(self):
        self.out = True


class Base(unittest.TestCase):
    def setUp(self):
        FakeLoginClient.instances = []
        self.s = Settings(bot_token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef12345", admin_ids={1}, allowed_ids={2},
                          secret_key="k")
        self.db = DB(":memory:")
        self.tg = FakeTG()
        self.hub = Hub(self.s, self.db, self.tg, AIRouter(self.db, "k", FakeClient([]), 5))
        self.exited = []
        self.make_client = lambda **kw: (lambda session: FakeLoginClient(**kw))
        self.hub.tguser._factory = self.make_client()
        self.bot = Bot(self.hub)
        self.bot.remote.exit_fn = lambda: self.exited.append(1)

    def say(self, uid, text, mid=10, **extra):
        m = {"message_id": mid, "chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "X"}}
        if text is not None:
            m["text"] = text
        m.update(extra)
        run(self.bot.handle({"update_id": 1, "message": m}))

    def press(self, data, uid=1):
        run(self.bot.handle({"update_id": 2, "callback_query": {"id": "c", "from": {"id": uid, "first_name": "X"},
                                                                  "data": data, "message": {"chat": {"id": uid}, "message_id": 5}}}))

    def last(self):
        return self.tg.sent[-1][1]

    def deleted(self, mid):
        return ("deleteMessage", {"chat_id": 1, "message_id": mid}) in self.tg.calls

    def tap_code(self, code):
        for d in code:
            self.press(f"lg:d:{d}")


class LoginTests(Base):
    def setup_api(self):
        self.bot.remote.set_api("12345678", HASH)

    def test_full_login_with_keypad_saves_encrypted_session(self):
        self.setup_api()
        self.say(1, "/login")
        self.assertIn("מספר הטלפון", self.last())
        self.say(1, "050-123 4567", mid=20)
        self.assertTrue(self.deleted(20))
        c = FakeLoginClient.instances[-1]
        self.assertEqual(c.phone, "+972501234567")                        # 2.47.4: the local 050 becomes +97250
        self.assertIn("לוח המספרים", [t for _, t, _ in self.tg.sent if "לוח המספרים" in t][-1])
        self.tap_code("12345")
        self.press("lg:ok")
        self.assertEqual(c.signed[-1], ("+972501234567", "12345", "h1", None))
        self.assertIn("דנה", self.last())
        raw = self.db.meta_get("tg_user_session_enc")
        self.assertTrue(raw) and self.assertNotIn("AAAA", raw)
        self.assertEqual(self.hub.tguser.session_string(), SESSION)
        self.assertNotIn(1, self.bot.remote.login)
        self.assertNotIn(1, self.bot.pending)

    def test_contact_button_and_two_step_password(self):
        self.setup_api()
        self.hub.tguser._factory = self.make_client(need_password=True)
        self.say(1, "/login")
        self.say(1, None, contact={"phone_number": "972501234567", "user_id": 1})
        self.tap_code("4321")
        self.press("lg:ok")
        self.assertIn("אימות דו-שלבי", self.last())
        self.say(1, "wrong", mid=31)
        self.assertTrue(self.deleted(31))
        self.assertIn("שגויה", self.last())
        self.say(1, "pw123", mid=32)
        self.assertTrue(self.deleted(32))
        self.assertIn("החשבון חובר", self.last())
        self.assertTrue(self.hub.tguser.configured())

    def test_wrong_and_expired_code_recover(self):
        self.setup_api()
        self.hub.tguser._factory = self.make_client(wrong_codes=1, expired=True)
        self.say(1, "/login")
        self.say(1, "+972501234567")
        c = FakeLoginClient.instances[-1]
        self.tap_code("11111")
        self.press("lg:ok")                      # expired -> new code requested automatically
        self.assertEqual(c.codes_sent, 2)
        self.assertEqual(self.bot.remote.login[1]["digits"], "")
        self.tap_code("22222")
        self.press("lg:ok")                      # wrong
        self.assertIn("הקוד שגוי", [t for _, t, _ in self.tg.sent if "שגוי" in t][-1])
        self.tap_code("33333")
        self.press("lg:ok")
        self.assertIn("החשבון חובר", self.last())

    def test_backspace_and_short_code(self):
        self.setup_api()
        self.say(1, "/login")
        self.say(1, "+972501234567")
        self.tap_code("12")
        self.press("lg:b")
        self.assertEqual(self.bot.remote.login[1]["digits"], "1")
        self.press("lg:ok")
        self.assertIn("קצר מדי", self.last())

    def test_missing_api_asks_for_it_and_hides_the_message(self):
        self.say(1, "/login")
        self.assertIn("api_hash", self.last())
        self.say(1, "bad", mid=40)
        self.assertTrue(self.deleted(40))
        self.assertIn("שני ערכים", self.last())
        self.say(1, f"12345678 {HASH}", mid=41)
        self.assertTrue(self.deleted(41))
        self.assertEqual((self.s.tg_api_id, self.s.tg_api_hash), (12345678, HASH))
        self.assertNotIn(HASH, self.db.meta_get("tg_api_enc"))
        self.assertIn("מספר הטלפון", self.last())

    def test_setapi_command_is_deleted_and_validated(self):
        self.say(1, "/setapi 12 nothex", mid=50)
        self.assertTrue(self.deleted(50))
        self.assertFalse(self.s.tg_api_hash)
        self.say(1, f"/setapi 12345678 {HASH}", mid=51)
        self.assertEqual(self.s.tg_api_id, 12345678)

    def test_api_survives_restart(self):
        self.setup_api()
        s2 = Settings(bot_token="1:T", admin_ids={1}, secret_key="k")
        hub2 = Hub(s2, self.db, FakeTG(), AIRouter(self.db, "k", FakeClient([]), 5))
        Bot(hub2)
        self.assertEqual((s2.tg_api_id, s2.tg_api_hash), (12345678, HASH))

    def test_invalid_phone_and_cancel(self):
        self.setup_api()
        self.say(1, "/login")
        self.say(1, "123")
        self.assertIn("מספר לא תקין", self.last())
        self.say(1, "❌ ביטול חיבור")
        self.assertNotIn(1, self.bot.remote.login)
        self.assertNotIn(1, self.bot.pending)

    def test_login_is_admin_only(self):
        self.say(2, "/login")
        self.assertNotIn(2, self.bot.remote.login)

    def test_logout_clears_session_and_logs_out_of_telegram(self):
        self.setup_api()
        self.hub.tguser.set_session(SESSION)
        self.say(1, "/logout")
        self.assertIn("לנתק", self.last())
        self.press("lg:outyes")
        self.assertEqual(self.hub.tguser.session_string(), "")
        self.assertTrue(FakeLoginClient.instances[-1].out)

    def test_expired_login_is_dropped(self):
        self.setup_api()
        self.say(1, "/login")
        self.bot.remote.login[1]["t"] -= 10_000
        self.say(1, "+972501234567")
        self.assertIn("פג", self.last())


class SettingsAndUsersTests(Base):
    def test_set_persists_and_validates(self):
        self.say(1, "/set max_download_mb 800")
        self.assertEqual(self.s.max_download_mb, 800)
        self.say(1, "/set max_download_mb 99999")
        self.assertIn("הטווח", self.last())
        self.say(1, "/set download_admin_only off")
        self.assertFalse(self.s.download_admin_only)
        self.say(1, "/set nonsense 1")
        self.assertIn("לא מוכרת", self.last())
        s2 = Settings(bot_token="1:T", admin_ids={1}, secret_key="k")
        Bot(Hub(s2, self.db, FakeTG(), AIRouter(self.db, "k", FakeClient([]), 5)))
        self.assertEqual((s2.max_download_mb, s2.download_admin_only), (800, False))

    def test_toggle_buttons(self):
        before = self.s.video_admin_only
        self.press("ad:tog:video_admin_only")
        self.assertEqual(self.s.video_admin_only, not before)
        self.press("ad:tog:send_mode")
        self.assertEqual(self.s.send_mode, "document")
        self.assertIn("הגדרות", self.last())

    def test_settings_are_admin_only(self):
        self.say(2, "/set max_download_mb 5")
        self.assertNotEqual(self.s.max_download_mb, 5)

    def test_allow_disallow_and_env_users_protected(self):
        self.say(1, "/allow 77")
        self.assertTrue(self.hub.is_allowed(77))
        s2 = Settings(bot_token="1:T", admin_ids={1}, allowed_ids={2}, secret_key="k")
        Bot(Hub(s2, self.db, FakeTG(), AIRouter(self.db, "k", FakeClient([]), 5)))
        self.assertIn(77, s2.allowed_ids)
        self.say(1, "/disallow 77")
        self.assertFalse(self.hub.is_allowed(77))
        self.say(1, "/disallow 2")
        self.assertIn("בשרת", self.last())
        self.assertTrue(self.hub.is_allowed(2))
        self.say(1, "/disallow 1")
        self.assertIn("מנהל", self.last())

    def test_non_admin_cannot_allow_themselves(self):
        self.say(2, "/allow 99")
        self.assertFalse(self.hub.is_allowed(99))

    def test_stranger_request_approve_and_deny(self):
        self.say(99, "hi")
        req = [x for x in self.tg.sent if x[0] == 1 and "בקשת גישה" in x[1]]
        self.assertEqual(len(req), 1)
        data = [b["callback_data"] for row in req[0][2]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(data, ["ad:allow:99", "ad:deny:99"])
        self.say(99, "hi again")                                   # no second notification within the hour
        self.assertEqual(len([x for x in self.tg.sent if x[0] == 1 and "בקשת גישה" in x[1]]), 1)
        self.press("ad:allow:99")
        self.assertTrue(self.hub.is_allowed(99))
        self.say(98, "hello")
        self.press("ad:deny:98")
        self.assertFalse(self.hub.is_allowed(98))
        self.bot.remote._asked.clear()
        n = len(self.tg.sent)
        self.say(98, "hello?")
        self.assertFalse([x for x in self.tg.sent[n:] if x[0] == 1])   # denied: admins are not bothered again

    def test_non_admin_cannot_approve(self):
        self.press("ad:allow:55", uid=2)
        self.assertFalse(self.hub.is_allowed(55))

    def test_autosync_add_remove(self):
        self.say(1, "/autosync add @mygroup")
        self.assertIn("@mygroup", self.s.tg_sync_groups)
        self.say(1, "/autosync remove @mygroup")
        self.assertNotIn("@mygroup", self.s.tg_sync_groups)


class OpsTests(Base):
    def test_redact_removes_secrets(self):
        txt = f"token {self.s.bot_token} key sk-abcdefghijklmnop12 sess {SESSION} gsk_abcdefghijkl12345 plain text"
        out = redact(txt, self.s.bot_token)
        for secret in (self.s.bot_token, "sk-abcdefghijklmnop12", SESSION, "gsk_abcdefghijkl12345"):
            self.assertNotIn(secret, out)
        self.assertIn("plain text", out)

    def test_logs_and_diag_never_contain_secrets(self):
        self.hub.tguser.set_session(SESSION)
        logging.getLogger("t").error("boom with %s and %s", self.s.bot_token, SESSION)
        self.say(1, "/logs 50")
        self.assertIn("boom", self.last())
        self.assertNotIn(self.s.bot_token, self.last())
        self.assertNotIn(SESSION, self.last())
        self.say(1, "/diag")
        name = [c for c in self.tg.calls if c[0] == "sendDocumentBytes"][-1]
        self.assertTrue(name[1]["name"].startswith("diag-"))
        report = run(self.bot.remote.diag_report())
        for secret in (self.s.bot_token, SESSION, "secret_key=k"):
            self.assertNotIn(secret, report)
        self.assertIn("max_download_mb", report)

    def test_restart_needs_confirmation_and_notifies_after(self):
        self.say(1, "/restart")
        self.assertEqual(self.exited, [])
        self.press("ad:restartyes")
        self.assertEqual(self.exited, [1])
        run(self.bot.remote.announce_restart())
        self.assertIn("חזרתי", self.last())
        n = len(self.tg.sent)
        run(self.bot.remote.announce_restart())
        self.assertEqual(len(self.tg.sent), n)

    def test_non_admin_cannot_restart_or_read_logs(self):
        self.press("ad:restartyes", uid=2)
        self.say(2, "/logs")
        self.say(2, "/diag")
        self.assertEqual(self.exited, [])
        self.assertFalse([c for c in self.tg.calls if c[0] == "sendDocumentBytes"])

    def test_admin_home_has_the_new_buttons(self):
        from app.admin_ui import TOPICS
        self.say(1, "/admin")
        home = [b.get("callback_data") for row in self.tg.sent[-1][2]["reply_markup"]["inline_keyboard"] for b in row]
        for t in TOPICS:                                   # five topics on the home screen
            self.assertIn(f"ad:t:{t}", home)
        data = [d for _n, _d, rows in TOPICS.values() for row in rows for _l, d in row]
        for need in ("ad:login", "ad:settings", "ad:users", "ad:logs", "ad:diag", "ad:restart"):
            self.assertIn(need, data)


if __name__ == "__main__":
    unittest.main()
