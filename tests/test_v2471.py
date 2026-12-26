"""2.47.1: the login says where Telegram really sent the code (the app of the right account, SMS, a call, e-mail), and
"📩 לא הגיע? לשלוח שוב" asks for the next way (auth.resendCode) instead of the same way again."""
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
from app.remote import Remote  # noqa: E402
from tests.test_v234 import hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


def T(name, **kw):
    return type(name, (), kw)()


def sent(kind, nxt=None, timeout=0, h="HASH1", **kw):
    return SimpleNamespace(type=T(kind, **kw), next_type=T(nxt) if nxt else None, timeout=timeout, phone_code_hash=h)


class WhereTests(unittest.TestCase):
    def test_app_of_the_second_account(self):
        text = Remote._where(sent("SentCodeTypeApp"), "scan", "+972501")
        self.assertIn("החשבון השני", text)
        self.assertIn("עוברים לחשבון השני", text)                         # not the user's own account
        self.assertIn("לא ב-SMS", text)

    def test_app_of_your_account(self):
        text = Remote._where(sent("SentCodeTypeApp"), "me", "+972501")
        self.assertIn("החשבון שלך", text)
        self.assertNotIn("עוברים לחשבון השני", text)

    def test_sms_call_and_email(self):
        self.assertIn("SMS למספר +972501", Remote._where(sent("SentCodeTypeSms"), "scan", "+972501"))
        self.assertIn("תתקשר", Remote._where(sent("SentCodeTypeCall"), "scan", "+972501"))
        self.assertIn("5 הספרות האחרונות", Remote._where(sent("SentCodeTypeMissedCall", length=5), "scan", "+972501"))
        self.assertIn("a***@g", Remote._where(sent("SentCodeTypeEmailCode", email_pattern="a***@g"), "scan"))

    def test_email_required_cannot_be_done_from_the_bot(self):
        text = Remote._where(sent("SentCodeTypeSetUpEmailRequired"), "scan")
        self.assertIn("אימייל", text)
        self.assertIn("/scanlogin", text)

    def test_the_next_way_is_offered(self):
        text = Remote._where(sent("SentCodeTypeApp", nxt="CodeTypeSms", timeout=60), "scan")
        self.assertIn("שולח אותו ב-SMS (אפשר אחרי 60 שניות)", text)


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.hub = hub_with_vault()
        self.bot = SimpleNamespace(_send=mock.AsyncMock(), pending={}, main_keyboard=lambda a: {}, tg=self.hub.tg)
        self.r = Remote(self.hub, self.bot)
        self.c = SimpleNamespace(send_code_request=mock.AsyncMock(return_value=sent("SentCodeTypeApp", nxt="CodeTypeSms")),
                                 connect=mock.AsyncMock())

    def start(self):
        self.r.login[1] = {"step": "phone", "chat": 7, "t": time.time(), "digits": "", "msg": 0, "target": "scan", "client": self.c}

    def test_the_message_says_where(self):
        self.start()
        run(self.r.send_code(1, 7, "+972 50-123-4567"))
        said = self.bot._send.call_args_list[0][0][1]
        self.assertIn("החשבון השני", said)
        self.assertIn("ב-SMS", said)

    def test_resend_asks_for_the_next_way(self):
        self.start()
        run(self.r.send_code(1, 7, "+972501234567"))
        calls = []

        async def call(req):
            calls.append(req)
            return sent("SentCodeTypeSms", h="HASH2")
        self.c.__call__ = None
        client = type("C", (), {"__call__": lambda s, req: call(req), "send_code_request": self.c.send_code_request})()
        self.r.login[1]["client"] = client
        with mock.patch.object(Remote, "_resend_request", side_effect=lambda p, h: ("resend", p, h)):
            run(self.r.on_login_callback(1, 7, "lg:re"))
        self.assertEqual(calls, [("resend", "+972501234567", "HASH1")])
        self.assertEqual(self.r.login[1]["hash"], "HASH2")
        self.assertTrue(any("SMS למספר" in c[0][1] for c in self.bot._send.call_args_list))

    def test_nothing_left_starts_over(self):
        self.start()
        run(self.r.send_code(1, 7, "+972501234567"))

        async def call(req):
            raise type("SendCodeUnavailableError", (Exception,), {})("all used")
        client = type("C", (), {"__call__": lambda s, req: call(req), "send_code_request": self.c.send_code_request})()
        self.r.login[1]["client"] = client
        with mock.patch.object(Remote, "_resend_request", side_effect=lambda p, h: ("resend", p, h)):
            run(self.r.on_login_callback(1, 7, "lg:re"))
        self.assertEqual(self.c.send_code_request.await_count, 2)

    def test_a_code_from_the_email(self):
        self.c.send_code_request = mock.AsyncMock(return_value=sent("SentCodeTypeEmailCode", email_pattern="s***@gmail.com"))
        self.start()
        run(self.r.send_code(1, 7, "+972501234567"))
        self.assertIn("s***@gmail.com", self.bot._send.call_args_list[0][0][1])
        reqs = []

        async def call(req):
            reqs.append(req)
        client = type("C", (), {"__call__": lambda s, req: call(req),
                                "sign_in": mock.AsyncMock(side_effect=AssertionError("not as a phone code"))})()
        self.r.login[1]["client"] = client
        self.r.login[1]["digits"] = "123456"
        with mock.patch.object(Remote, "_email_sign_in", side_effect=lambda p, h, c: ("email", p, h, c)), \
                mock.patch.object(self.r, "_finish", mock.AsyncMock()) as fin:
            run(self.r.submit_code(1, 7))
        self.assertEqual(reqs, [("email", "+972501234567", "HASH1", "123456")])
        fin.assert_awaited()

    def test_the_button_says_how(self):
        _, kb = self.r._keypad({"digits": "", "next": "CodeTypeCall"})
        self.assertIn("📞 לקבל את הקוד בשיחה", [b["text"] for row in kb["inline_keyboard"] for b in row])
        _, kb = self.r._keypad({"digits": "", "next": "CodeTypeSms"})
        self.assertIn("📱 לשלוח ב-SMS", [b["text"] for row in kb["inline_keyboard"] for b in row])

    def test_no_other_way(self):
        self.assertIn("לא מציעה דרך אחרת", Remote._where(sent("SentCodeTypeApp"), "scan"))

    def test_the_button(self):
        st = {"digits": ""}
        _, kb = self.r._keypad(st)
        labels = [b["text"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("📩 לא הגיע? לשלוח שוב", labels)


if __name__ == "__main__":
    unittest.main()
