"""2.35.1: rvis/gvis work out the viewer's sets once per query, not once per row (the bot froze on big catalogs)."""
import os
import sys
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.restrict import as_viewer  # noqa: E402
from tests.test_features import make_hub  # noqa: E402


class RvisOncePerQuery(unittest.TestCase):
    def test_blocked_not_called_per_row(self):
        hub = make_hub()
        with hub.db._lock:
            hub.db.conn.executemany("INSERT INTO movies(type,title,hidden,key) VALUES('movie',?,0,?)",
                                    [(f"T{i}", f"k{i}") for i in range(500)])
            hub.db.conn.commit()
        hub.db.x("UPDATE movies SET rflags=1 WHERE id % 2 = 0")
        hub.restrict.changed()
        r, calls = hub.restrict, []
        orig = r.blocked
        r.blocked = lambda *a, **k: (calls.append(1), orig(*a, **k))[1]
        with as_viewer(5):
            n = hub.db.one("SELECT COUNT(*) c FROM movies WHERE hidden=0 AND rvis(id)")["c"]
        self.assertEqual(n, 250)                     # the hidden half stays hidden
        self.assertLessEqual(len(calls), 1)          # one look for the whole query, not one per row

    def test_change_is_seen_at_once(self):
        hub = make_hub()
        with hub.db._lock:
            hub.db.conn.execute("INSERT INTO movies(type,title,hidden,key) VALUES('movie','A',0,'a')")
            hub.db.conn.commit()
        q = "SELECT COUNT(*) c FROM movies WHERE hidden=0 AND rvis(id)"
        with as_viewer(5):
            self.assertEqual(hub.db.one(q)["c"], 1)
            hub.db.x("UPDATE movies SET rflags=1")
            hub.restrict.changed()
            self.assertEqual(hub.db.one(q)["c"], 0)


if __name__ == "__main__":
    unittest.main()
