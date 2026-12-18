"""2.37.0: the movies app in METFLIX's look — the newest title is always the first banner, no "watch with a friend"
in the movies app, the banner under a see-through header, the top-rated row with numbers, METFLIX's font."""
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("HUB_DISABLE_TTS", "1")
from tests import _httpx_stub  # noqa: E402,F401
from tests.test_features import make_hub  # noqa: E402
from tests.test_v234 import add_title  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "web" / "movies.html").read_text(encoding="utf-8")


class NewestFirstTests(unittest.TestCase):
    def test_the_newest_title_is_the_first_banner(self):
        hub = make_hub()
        db = hub.db
        old, _ = add_title(db, "ישן עם רקע")
        db.x("UPDATE movies SET backdrop='/b.jpg', added=? WHERE id=?", (time.time() - 86400 * 5, old))
        new, _ = add_title(db, "חדש בלי רקע")          # a poster only, uploaded now
        db.x("UPDATE movies SET added=? WHERE id=?", (time.time(), new))
        h = hub.movies.home()
        self.assertEqual(h["hero"][0]["id"], new)
        self.assertEqual(h["hero"][0]["badge"], "עלה עכשיו")
        self.assertEqual(len({c["id"] for c in h["hero"]}), len(h["hero"]), "no title twice")


class MoviesPageTests(unittest.TestCase):
    def test_no_watching_together_in_the_movies_app(self):
        self.assertNotIn('onclick: () => watchTogether(it)', PAGE)

    def test_metflix_look(self):
        self.assertIn('url(fonts/Assistant.ttf)', PAGE)
        self.assertTrue((ROOT / "web" / "fonts" / "Assistant.ttf").exists())
        self.assertTrue((ROOT / "web" / "fonts" / "Assistant-OFL.txt").exists())
        for piece in ('class: "btn white"', 'class: "hero under"', '" ranked"', 'class: "tag new"', "--top-h", ".slide.fresh"):
            self.assertIn(piece, PAGE)


if __name__ == "__main__":
    unittest.main()
