"""2.48.0: login by QR code (/scanqr): a QR made with no package, shown and renewed in place, the scan finishes the
login (or asks for the 2-step password); the phone step, the keypad and /scanaccount all offer it."""
import asyncio
import base64
import datetime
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
from app import qrimg, remote  # noqa: E402
from app.remote import Remote  # noqa: E402
from tests.test_v234 import hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class QrImageTests(unittest.TestCase):
    def test_png(self):
        data = qrimg.png("tg://login?token=" + base64.urlsafe_b64encode(os.urandom(32)).decode())
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_sizes(self):
        self.assertEqual(len(qrimg.encode("hi")), 21)                           # version 1
        self.assertEqual(len(qrimg.encode("x" * 62)), 33)                       # version 4, M
        with self.assertRaises(ValueError):
            qrimg.encode("x" * 400)

    def test_it_reads_back(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("no OpenCV to read it back")
        det = cv2.QRCodeDetector()
        wechat = getattr(cv2, "wechat_qrcode_WeChatQRCode", None)
        w = wechat() if wechat else None
        for n in (1, 16, 32, 48, 64, 100):
            text = "tg://login?token=" + base64.urlsafe_b64encode(os.urandom(n)).decode()
            img = cv2.imdecode(np.frombuffer(qrimg.png(text, scale=8), np.uint8), cv2.IMREAD_GRAYSCALE)
            got = det.detectAndDecode(img)[0]
            if got != text and w is not None:
                got = (w.detectAndDecode(img)[0] or ("",))[0]
            self.assertEqual(got, text, n)


class FakeQr:
    def __init__(self, waits):
        self.waits = list(waits)
        self.made = 1
        self.expires = datetime.datetime.now(tz=datetime.timezone.utc) + datetime.timedelta(seconds=30)

    @property
    def url(self):
        return f"tg://login?token=T{self.made}"

    async def wait(self, timeout=None):
        w = self.waits.pop(0)
        if isinstance(w, asyncio.TimeoutError):                                # the code ran out meanwhile
            self.expires = datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(seconds=1)
        if isinstance(w, BaseException) or (isinstance(w, type) and issubclass(w, BaseException)):
            raise w
        return w

    async def recreate(self):
        self.made += 1
        self.expires = datetime.datetime.now(tz=datetime.timezone.utc) + datetime.timedelta(seconds=30)


class FakeTG:
    def __init__(self):
        self.photos, self.edits, self.deleted = [], [], []

    async def send_photo_bytes(self, chat, data, caption="", reply_markup=None):
        self.photos.append((chat, data, caption))
        return {"message_id": 900 + len(self.photos)}

    async def call_files(self, method, files, **p):
        self.edits.append((method, p))
        return True

    async def call(self, method, **p):
        if method == "deleteMessage":
            self.deleted.append(p["message_id"])
        return True


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.hub = hub_with_vault()
        self.tg = FakeTG()
        self.bot = SimpleNamespace(_send=mock.AsyncMock(), pending={}, main_keyboard=lambda a: {}, tg=self.tg)
        self.r = Remote(self.hub, self.bot)
        self.r.api_ready = lambda: True

    def start(self, qr):
        c = SimpleNamespace(connect=mock.AsyncMock(), qr_login=mock.AsyncMock(return_value=qr), disconnect=mock.AsyncMock())
        self.r._make_client = lambda: c

        async def go():
            await self.r.qr_start(1, 7, target="scan")
            task = self.r.login[1]["task"]
            await asyncio.wait_for(task, 5)
        return c, go

    def test_scanned_after_one_renewal(self):
        qr = FakeQr([asyncio.TimeoutError(), SimpleNamespace(id=900)])
        _, go = self.start(qr)
        with mock.patch.object(self.r, "_finish", mock.AsyncMock()) as fin:
            run(go())
        fin.assert_awaited_with(1, 7)
        self.assertEqual(len(self.tg.photos), 1)                               # one picture...
        self.assertEqual(self.tg.edits[0][0], "editMessageMedia")             # ...renewed in place
        self.assertIn(901, self.tg.deleted)                                    # and gone once scanned
        self.assertIn("קישור מכשיר", self.bot._send.call_args_list[0][0][1])

    def test_scanned_without_the_update(self):
        qr = FakeQr([asyncio.TimeoutError()])

        async def recreate():
            qr._resp = type("LoginTokenSuccess", (), {"authorization": SimpleNamespace(user=SimpleNamespace(id=900))})()
        qr.recreate = recreate
        c, go = self.start(qr)
        c._on_login = mock.AsyncMock()
        with mock.patch.object(self.r, "_finish", mock.AsyncMock()) as fin:
            run(go())
        c._on_login.assert_awaited()
        fin.assert_awaited_with(1, 7)

    def test_two_step_password_after_the_scan(self):
        qr = FakeQr([type("SessionPasswordNeededError", (Exception,), {})()])
        _, go = self.start(qr)
        run(go())
        self.assertEqual(self.bot.pending[1], "login_pw")
        self.assertEqual(self.r.login[1]["step"], "password")
        self.assertIn("סיסמה", self.bot._send.call_args[0][1])

    def test_gives_up_after_the_wait(self):
        qr = FakeQr([asyncio.TimeoutError()] * 5)
        _, go = self.start(qr)
        with mock.patch.object(remote, "QR_WAIT", 0):
            run(go())
        self.assertNotIn(1, self.r.login)
        self.assertIn("/scanqr", self.bot._send.call_args[0][1])

    def test_cancel_stops_it(self):
        async def go():
            qr = FakeQr([])

            async def forever(timeout=None):
                await asyncio.sleep(30)
            qr.wait = forever
            c = SimpleNamespace(connect=mock.AsyncMock(), qr_login=mock.AsyncMock(return_value=qr), disconnect=mock.AsyncMock())
            self.r._make_client = lambda: c
            await self.r.qr_start(1, 7, target="scan")
            task = self.r.login[1]["task"]
            await asyncio.sleep(0)
            await self.r.on_login_callback(1, 7, "lg:x")
            await asyncio.sleep(0)
            return task
        task = run(go())
        self.assertTrue(task.cancelled() or task.done())
        self.assertNotIn(1, self.r.login)
        self.assertIn(901, self.tg.deleted)

    def test_offered_everywhere(self):
        run(self.r.login_start(1, 7, target="scan"))
        kb = self.bot._send.call_args[1]["reply_markup"]["keyboard"]
        self.assertIn(remote.QR_BUTTON, [b["text"] for row in kb for b in row])
        _, ikb = self.r._keypad({"digits": ""})
        self.assertIn("lg:qr", [b["callback_data"] for row in ikb["inline_keyboard"] for b in row])
        from app.groups_v232 import GroupsUI
        bot = SimpleNamespace(_send=mock.AsyncMock())
        run(GroupsUI(self.hub, bot).account_screen(7))
        self.assertIn("g2:sqr", [b["callback_data"] for row in bot._send.call_args[1]["reply_markup"]["inline_keyboard"] for b in row])

    def test_the_phone_step_button_starts_it(self):
        run(self.r.login_start(1, 7, target="scan"))
        with mock.patch.object(self.r, "qr_start", mock.AsyncMock()) as q:
            run(self.r.handle_text(1, 7, "login_phone", remote.QR_BUTTON, None))
        q.assert_awaited_with(1, 7, target="scan")

    def test_the_picture_says_until_when(self):
        qr = FakeQr([SimpleNamespace(id=900)])
        _, go = self.start(qr)
        with mock.patch.object(self.r, "_finish", mock.AsyncMock()):
            run(go())
        caption = self.tg.photos[0][2]
        self.assertRegex(caption, r"תקף עד \d\d:\d\d:\d\d")

    def test_a_fresh_qr_now(self):
        async def go():
            qr = FakeQr([])

            async def forever(timeout=None):
                await asyncio.sleep(30)
            qr.wait = forever
            c = SimpleNamespace(connect=mock.AsyncMock(), qr_login=mock.AsyncMock(return_value=qr), disconnect=mock.AsyncMock())
            self.r._make_client = lambda: c
            await self.r.qr_start(1, 7, target="scan")
            first = self.r.login[1]["task"]
            said = await self.r.on_login_callback(1, 7, "lg:qrnew")
            await asyncio.sleep(0)
            second = self.r.login[1]["task"]
            out = (qr.made, said, first.cancelled() or first.done(), second is not first)
            await self.r.cancel_login(1)
            return out
        made, said, first_gone, new_task = run(go())
        self.assertEqual(made, 2)                                              # a new code
        self.assertIn("לצלם", said)
        self.assertTrue(first_gone and new_task)                               # the wait starts over for it
        self.assertEqual(self.tg.edits[0][0], "editMessageMedia")
        kb = self.r._qr_kb()
        self.assertIn("lg:qrnew", [b["callback_data"] for row in kb["inline_keyboard"] for b in row])

    def test_an_expired_scan_says_what_to_do(self):
        e = type("AuthTokenExpiredError", (Exception,), {})()
        self.assertIn("QR חדש עכשיו", self.r._login_error(e))

    def test_left_time(self):
        qr = FakeQr([])
        self.assertTrue(5 <= Remote._qr_left(qr) <= 31)
        _ = time


if __name__ == "__main__":
    unittest.main()
