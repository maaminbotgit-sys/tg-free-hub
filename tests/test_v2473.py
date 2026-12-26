"""2.47.3: the big "files waiting per source chat" count runs on the side connection (it held the lock every other
query waits for: "event loop blocked for 14.7s") and is kept for 10 minutes, shared by the bot joining and the scan
account following."""
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from tests.test_v234 import add_title, hub_with_vault  # noqa: E402


class SideTests(unittest.TestCase):
    def setUp(self):
        self.hub = hub_with_vault()
        self.db = self.hub.db
        add_title(self.db, "Film", "movie", ((0, 0),))

    def test_counted_once_on_the_side_connection_and_shared(self):
        from app import scan_setup
        scan_setup.forget_waiting(self.db)
        real_q = self.db.q                                             # in memory the side read is the usual one
        side, main = [], []
        with mock.patch.object(self.db, "q_side", side_effect=lambda sql, a=(): (side.append(sql), real_q(sql, a))[1]), \
                mock.patch.object(self.db, "q", side_effect=lambda sql, a=(): (main.append(sql), real_q(sql, a))[1]):
            self.assertEqual(self.hub.botjoin.waiting_groups(), [-1001])
            self.assertEqual(self.hub.scansetup.candidates(), [-1001])
        self.assertEqual(sum("NOT EXISTS" in s for s in side), 1)             # once, for both
        self.assertFalse([s for s in main if "NOT EXISTS" in s])              # never behind the lock

    def test_forgotten_on_demand(self):
        from app import scan_setup
        scan_setup.waiting_by_chat(self.db)
        add_title(self.db, "Other", "movie", ((0, 0),), chat=-1002)
        self.assertNotIn(-1002, scan_setup.waiting_by_chat(self.db))          # kept for 10 minutes
        scan_setup.forget_waiting(self.db)
        self.assertIn(-1002, scan_setup.waiting_by_chat(self.db))


if __name__ == "__main__":
    unittest.main()
