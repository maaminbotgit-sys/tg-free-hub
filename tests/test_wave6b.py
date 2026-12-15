"""Wave 6 part B (2.14.0): look and design. The pages are checked in a browser; here: the bot side and the wiring."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import botstyle  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_KEYS = ["color_themes", "auto_theme_schedule", "amoled_black", "card_radius_setting", "motion_setting", "page_transitions",
            "branded_loader", "icon_set_unify", "hebrew_font", "title_text_fit", "tablet_layout", "landscape_layout",
            "bottom_nav_edit", "tab_active_indicator", "thumb_friendly", "compact_mode", "list_view_toggle", "badge_color_system",
            "role_ui_tint", "theme_preview"]


class Wave6BTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()

    def on(self, *keys):
        self.hub.core.reg.set_many(list(keys), "on", 1, with_deps=True)

    def test_built_and_off_by_default(self):
        for k in WEB_KEYS + ["blur_backdrop", "poster_fallback_art", "bot_message_style", "bot_button_icons"]:
            f = self.hub.core.reg.get(k)
            self.assertEqual((f["build_status"], f["state"]), ("built", "off"), k)

    def test_every_switch_is_read_by_the_page_code(self):
        js = open(os.path.join(ROOT, "web/core/design.js"), encoding="utf-8").read()
        for k in WEB_KEYS:
            self.assertIn(f'"{k}"', js, k)
        mv = open(os.path.join(ROOT, "web/movies.html"), encoding="utf-8").read()
        self.assertIn('fon("blur_backdrop")', mv)
        self.assertIn('fon("poster_fallback_art")', mv)
        for page in ("index", "movies", "music", "my", "me"):
            html = open(os.path.join(ROOT, f"web/{page}.html"), encoding="utf-8").read()
            self.assertLess(html.index("core/ux.js"), html.index("core/design.js"), page)

    def test_message_style(self):
        p = {"chat_id": 1, "text": "כותרת\nשורה <b>2</b> & עוד"}
        self.assertEqual(botstyle.apply("sendMessage", p), p)            # off: untouched
        self.on("bot_message_style")
        r = botstyle.apply("sendMessage", p)
        self.assertEqual(r["parse_mode"], "HTML")
        self.assertEqual(r["text"], "<b>כותרת</b>\nשורה &lt;b&gt;2&lt;/b&gt; &amp; עוד")
        self.assertEqual(botstyle.apply("sendMessage", {"text": "שורה אחת"}), {"text": "שורה אחת"})
        md = {"text": "א\nב", "parse_mode": "Markdown"}
        self.assertEqual(botstyle.apply("sendMessage", md), md)            # already formatted: left alone
        link = {"text": "https://t.me/x\nב"}
        self.assertEqual(botstyle.apply("sendMessage", link), link)

    def test_button_icons(self):
        mk = {"inline_keyboard": [[{"text": "ביטול", "callback_data": "x"}, {"text": "✅ כבר", "callback_data": "y"},
                                   {"text": "כניסה", "callback_data": "z"}, {"text": "לא עכשיו", "callback_data": "w"}]]}
        self.assertEqual(botstyle.apply("sendMessage", {"text": "a", "reply_markup": mk})["reply_markup"], mk)
        self.on("bot_button_icons")
        row = botstyle.apply("sendMessage", {"text": "a", "reply_markup": mk})["reply_markup"]["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in row], ["✖️ ביטול", "✅ כבר", "כניסה", "❌ לא עכשיו"])
        self.assertEqual(row[0]["callback_data"], "x")
        self.assertTrue(botstyle.has_symbol("🎬 סרטים"))
        self.assertFalse(botstyle.has_symbol("סרטים"))

    def test_role_extra_in_manifest(self):
        from app.registry.surfaces import Viewer
        self.assertNotIn("role", self.hub.core.ui_manifest(Viewer("app", 1, True))["extras"])
        self.on("role_ui_tint")
        self.assertEqual(self.hub.core.ui_manifest(Viewer("app", 1, True))["extras"]["role"], "admin")
        self.assertNotIn("role", self.hub.core.ui_manifest(Viewer("app", 5, False))["extras"])

    def test_qr_and_null_guard_in_shared_code(self):
        ux = open(os.path.join(ROOT, "web/core/ux.js"), encoding="utf-8").read()
        self.assertTrue(re.search(r"x != null && x !== false", ux))


if __name__ == "__main__":
    unittest.main()
