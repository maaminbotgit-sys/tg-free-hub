"""2.29.0 panel_prev_next: "⬅️ הקודם" / "הבא ➡️" under every panel of the bot (app/panelnav.py, in TG.call)."""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.panelnav import NEXT, PREV, decorate, is_panel, strip  # noqa: E402
from app.telegram import TG  # noqa: E402
from tests.test_features import make_hub  # noqa: E402


def run(c):
    return asyncio.run(c)


class R:
    def __init__(self, d):
        self.d = d
        self.status_code = 200

    def json(self):
        return self.d


class FakeClient:
    """Telegram's answers: every message gets a new id; edits answer with the message."""
    def __init__(self):
        self.calls = []
        self.mid = 100
        self.fail = None

    async def post(self, url, json=None, data=None, files=None, timeout=None):
        method = url.rsplit("/", 1)[1]
        p = json if json is not None else dict(data or {})
        self.calls.append((method, p))
        if self.fail and method == self.fail[0]:
            return R({"ok": False, "description": self.fail[1], "error_code": 400})
        if method.startswith("send"):
            self.mid += 1
            res = {"message_id": self.mid, "chat": {"id": int(p.get("chat_id"))}}
            if method == "sendPhoto":
                res["photo"] = [{"file_id": "small"}, {"file_id": f"PH{self.mid}"}]
            return R({"ok": True, "result": res})
        if method == "editMessageMedia":
            return R({"ok": True, "result": {"message_id": p["message_id"], "photo": [{"file_id": "x"}, {"file_id": "PH-new"}]}})
        return R({"ok": True, "result": {"message_id": p.get("message_id"), "chat": {"id": p.get("chat_id")}} if method.startswith("edit") else True})


def kb(*names):
    return {"inline_keyboard": [[{"text": n, "callback_data": "x:" + n}] for n in names]}


class PanelNavTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.hub.core.reg.set_state("panel_prev_next", "on", 1, force=True)
        self.c = FakeClient()
        self.tg = TG("1:T", self.c)
        self.nav = self.tg.nav

    def last(self, method):
        return [p for m, p in self.c.calls if m == method][-1]

    def rows(self, p):
        return p["reply_markup"]["inline_keyboard"]

    def press(self, mid, step):
        return run(self.nav.press(self.tg, 5, mid, step))

    def test_default_on_and_registered(self):
        self.assertIn("panel_prev_next", features.LIVE)
        self.assertIn("panel_prev_next", features.DEFAULT_ON)
        self.assertTrue(self.hub.core.reg.has("panel_prev_next"))

    def test_what_is_a_panel(self):
        self.assertTrue(is_panel(kb("a", "b")))
        self.assertFalse(is_panel(kb("a")))                                           # one button (ביטול, קראתי) is not a menu
        self.assertFalse(is_panel({"inline_keyboard": [[{"text": "x", "url": "https://a"}, {"text": "y", "url": "https://b"}]]}))
        self.assertFalse(is_panel({"keyboard": [["a", "b"]]}))
        d = decorate(decorate(kb("a", "b")))
        self.assertEqual(sum(1 for r in d["inline_keyboard"] for b in r if b["callback_data"].startswith("nv:")), 2)   # once
        self.assertEqual(d["inline_keyboard"][-1][0]["callback_data"], PREV)
        self.assertEqual(strip(d), kb("a", "b"))

    def test_send_gets_the_row(self):
        run(self.tg.send_message(5, "תפריט", reply_markup=kb("a", "b")))
        rows = self.rows(self.last("sendMessage"))
        self.assertEqual([b["callback_data"] for b in rows[-1]], [PREV, NEXT])
        run(self.tg.send_message(5, "קובץ", reply_markup=kb("ביטול")))
        self.assertEqual(len(self.rows(self.last("sendMessage"))), 1)                  # not a panel: as before
        run(self.tg.send_message(5, "שלום"))
        self.assertNotIn("reply_markup", self.last("sendMessage"))

    def test_back_and_forward(self):
        m = run(self.tg.send_message(5, "<b>בית</b>", parse_mode="HTML", reply_markup=kb("a", "b")))["message_id"]
        self.assertEqual(self.press(m, -1), "אין מסך קודם בתפריט הזה")
        run(self.tg.call("editMessageText", chat_id=5, message_id=m, text="מסך א", reply_markup=kb("a1", "a2")))
        run(self.tg.call("editMessageText", chat_id=5, message_id=m, text="מסך ב", reply_markup=kb("b1", "b2", "b3")))
        self.assertEqual(self.nav.where(5, m), (2, 3))
        self.assertEqual(self.press(m, 1), "זה המסך האחרון")
        self.assertEqual(self.press(m, -1), "")
        p = self.last("editMessageText")
        self.assertEqual(p["text"], "מסך א")
        self.assertEqual([b["callback_data"] for r in self.rows(p) for b in r], ["x:a1", "x:a2", PREV, NEXT])
        self.assertEqual(self.nav.where(5, m), (1, 3))                                # moving does not add screens
        self.press(m, -1)
        p = self.last("editMessageText")
        self.assertEqual((p["text"], p["parse_mode"]), ("<b>בית</b>", "HTML"))         # exactly as it was
        self.assertEqual(self.press(m, -1), "זה המסך הראשון")
        self.press(m, 1)
        self.press(m, 1)
        self.assertEqual(self.last("editMessageText")["text"], "מסך ב")
        # back, then a new screen: the screens after it go (like a browser)
        self.press(m, -1)
        run(self.tg.call("editMessageText", chat_id=5, message_id=m, text="מסך ג", reply_markup=kb("c1", "c2")))
        self.assertEqual(self.nav.where(5, m), (2, 3))
        self.assertEqual(self.press(m, 1), "זה המסך האחרון")

    def test_same_menu_updates_the_screen(self):
        m = run(self.tg.send_message(5, "מתגים", reply_markup=kb("on", "off")))["message_id"]
        run(self.tg.call("editMessageText", chat_id=5, message_id=m, text="מתגים (עודכן)", reply_markup={"inline_keyboard": [[{"text": "✅", "callback_data": "x:on"}], [{"text": "⬜", "callback_data": "x:off"}]]}))
        self.assertEqual(self.nav.where(5, m), (0, 1))                                # a switch that changed its mark
        run(self.tg.call("editMessageReplyMarkup", chat_id=5, message_id=m, reply_markup=kb("on", "off")))
        self.assertEqual(self.nav.where(5, m), (0, 1))
        self.assertEqual([b["callback_data"] for b in self.rows(self.last("editMessageReplyMarkup"))[-1]], [PREV, NEXT])

    def test_buttons_taken_away(self):
        m = run(self.tg.send_message(5, "a", reply_markup=kb("a", "b")))["message_id"]
        run(self.tg.call("editMessageText", chat_id=5, message_id=m, text="b", reply_markup=kb("c", "d")))
        run(self.tg.call("editMessageReplyMarkup", chat_id=5, message_id=m, reply_markup={"inline_keyboard": []}))
        self.assertEqual(self.nav.where(5, m), (0, 0))
        self.assertEqual(self.rows(self.last("editMessageReplyMarkup")), [])            # we never add buttons to an empty one
        m2 = run(self.tg.send_message(5, "a", reply_markup=kb("a", "b")))["message_id"]
        run(self.tg.call("editMessageText", chat_id=5, message_id=m2, text="הסתיים"))   # no buttons any more
        self.assertEqual(self.nav.where(5, m2), (0, 0))

    def test_photo_panels(self):
        m = run(self.tg.call("sendPhoto", chat_id=5, photo="https://img/1.jpg", caption="סרט 1", reply_markup=kb("a", "b")))["message_id"]
        run(self.tg.call("editMessageMedia", chat_id=5, message_id=m, media={"type": "photo", "media": "https://img/2.jpg", "caption": "סרט 2"}, reply_markup=kb("c", "d")))
        run(self.tg.call("editMessageCaption", chat_id=5, message_id=m, caption="סרט 2 - פרטים", reply_markup=kb("e", "f")))
        self.assertEqual(self.press(m, -1), "")
        self.assertEqual(self.last("editMessageCaption")["caption"], "סרט 2")           # same picture: only the caption
        self.assertEqual(self.press(m, -1), "")
        p = self.last("editMessageMedia")
        self.assertEqual((p["media"]["media"], p["media"]["caption"]), (f"PH{m}", "סרט 1"))   # the picture comes back too
        mb = run(self.tg.send_photo_bytes(5, b"jpg", "צילום", reply_markup=kb("a", "b")))["message_id"]
        self.assertIn("nv:p", [p for m_, p in self.c.calls if m_ == "sendPhoto"][-1]["reply_markup"])
        self.assertEqual(self.nav.where(5, mb), (0, 1))

    def test_errors_and_off(self):
        m = run(self.tg.send_message(5, "a", reply_markup=kb("a", "b")))["message_id"]
        run(self.tg.call("editMessageText", chat_id=5, message_id=m, text="b", reply_markup=kb("c", "d")))
        self.c.fail = ("editMessageText", "Bad Request: message is not modified")
        self.assertEqual(self.press(m, -1), "")
        self.c.fail = ("editMessageText", "Bad Request: message to edit not found")
        self.assertEqual(self.press(m, 1), "לא הצלחתי להציג את המסך")
        self.c.fail = None
        self.hub.core.reg.set_state("panel_prev_next", "off", 1, force=True)
        run(self.tg.send_message(5, "a", reply_markup=kb("a", "b")))
        self.assertEqual(len(self.rows(self.last("sendMessage"))), 2)                  # off: exactly as before

    def test_limits(self):
        from app import panelnav
        m = run(self.tg.send_message(5, "0", reply_markup=kb("a", "b")))["message_id"]
        for i in range(30):
            run(self.tg.call("editMessageText", chat_id=5, message_id=m, text=str(i), reply_markup=kb(f"p{i}", f"q{i}")))
        self.assertEqual(self.nav.where(5, m)[1], panelnav.MAX_DEPTH)
        old = panelnav.MAX_MSGS
        panelnav.MAX_MSGS = 5
        try:
            for _ in range(8):
                run(self.tg.send_message(5, "x", reply_markup=kb("a", "b")))
            self.assertEqual(len(self.nav.hist), 5)
        finally:
            panelnav.MAX_MSGS = old

    def test_bot_callback(self):
        from app.bot import Bot
        bot = Bot(self.hub)
        calls = []

        class T:
            nav = self.nav

            async def call(_, method, **p):
                calls.append((method, p))
                return await self.tg.call(method, **p)
        bot.tg = T()
        m = run(self.tg.send_message(5, "a", reply_markup=kb("a", "b")))["message_id"]
        run(self.tg.call("editMessageText", chat_id=5, message_id=m, text="b", reply_markup=kb("c", "d")))
        cb = {"id": "q1", "from": {"id": 5}, "data": PREV, "message": {"message_id": m, "chat": {"id": 5}, "reply_markup": decorate(kb("c", "d"))}}
        run(bot.on_callback(cb))
        self.assertEqual(calls[0][0], "editMessageText")
        self.assertEqual(calls[0][1]["text"], "a")
        self.assertEqual(calls[-1], ("answerCallbackQuery", {"callback_query_id": "q1"}))
        run(bot.on_callback({**cb, "id": "q2"}))
        self.assertEqual(calls[-1][1]["text"], "זה המסך הראשון")
        self.hub.core.reg.set_state("panel_prev_next", "off", 1, force=True)
        calls.clear()
        run(bot.on_callback({**cb, "id": "q3"}))
        self.assertEqual(calls[0][0], "editMessageReplyMarkup")                         # off: only our row goes
        self.assertEqual(calls[0][1]["reply_markup"], kb("c", "d"))
        self.assertEqual(calls[-1][1]["text"], "התכונה כבויה כרגע")


class WebAndUpdaterTests(unittest.TestCase):
    def test_web_panels(self):
        web = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
        rd = lambda p: open(os.path.join(web, p), encoding="utf-8").read()  # noqa: E731
        self.assertIn("function prevNext(", rd("index.html"))
        self.assertIn("prevNext(ADMIN_TABS", rd("index.html"))
        self.assertIn("prevNext(SUB", rd("core/admin-x.js"))
        self.assertIn("window.prevNext(tabs()", rd("core/admin-core.js"))

    def test_updater_takes_scripts_and_guides(self):
        from app.updater import allowed
        for p in ("app/bot.py", "web/index.html", "tests/x.py", "requirements.txt", "scripts/feat.py", "CHANGELOG_HE.md",
                  "ideas_by_wave/WAVE_10.md", "MANUAL_HE.txt"):
            self.assertTrue(allowed(p), p)
        for p in (".env", "data/hub.db", "deploy/update.sh", "Dockerfile", ".github/workflows/x.yml", "docs/x.md", ".hidden.md"):
            self.assertFalse(allowed(p), p)


if __name__ == "__main__":
    unittest.main()
