"""2.47.4: a number written the Israeli way (050-..., 972 050..., 00972...) is sent to Telegram as +97250..., not as
"+0501..." (which Telegram may read as someone else's number), and the code message shows the number it used."""
import os
import sys
import unittest
from types import SimpleNamespace

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.remote import Remote  # noqa: E402


class PhoneTests(unittest.TestCase):
    def test_israeli_ways_of_writing_it(self):
        for raw in ("050-123-4567", "0501234567", "+972501234567", "972501234567", "972 050 123 4567",
                    "00972501234567", "+972 50-123-4567", "+9720501234567"):
            self.assertEqual(Remote.clean_phone(raw), "+972501234567", raw)

    def test_other_countries_untouched(self):
        self.assertEqual(Remote.clean_phone("+1 (415) 555-0100"), "+14155550100")
        self.assertEqual(Remote.clean_phone("+44 7700 900123"), "+447700900123")

    def test_the_message_shows_the_number(self):
        sent = SimpleNamespace(type=type("SentCodeTypeApp", (), {})(), next_type=None, timeout=0)
        text = Remote._where(sent, "scan", "+972501234567")
        self.assertIn("+972 50-123-4567", text)
        self.assertIn("זה לא המספר של החשבון השני", text)


if __name__ == "__main__":
    unittest.main()
