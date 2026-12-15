"""Static checks of the pages in web/ (no browser needed)."""
import re
import time
import unittest
from pathlib import Path

from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()

WEB = Path(__file__).resolve().parent.parent / "web"


class PageTests(unittest.TestCase):
    def test_dollar_helper_defined_before_use(self):
        """2.6.1: the management app opened blank - `$` was used one line before `const $` (a crash in JS)."""
        for page in sorted(WEB.glob("*.html")):
            src = page.read_text(encoding="utf-8")
            for script in re.findall(r"<script>(.*?)</script>", src, re.S):
                m = re.search(r"^\s*const \$ = ", script, re.M)
                if not m:
                    continue
                first_use = re.search(r"(?<![\w.$])\$\(", script)
                self.assertGreaterEqual(first_use.start(), m.start(), f"{page.name}: $ used before it is defined")


class HomeCacheTests(unittest.TestCase):
    def test_stale_home_served_while_fresh_one_is_built(self):
        from app.movies.catalog import Movies
        mv = Movies.__new__(Movies)
        calls = []
        mv._home = lambda: calls.append(1) or {"stats": {"titles": 5}, "n": len(calls)}
        mv.stats = lambda: {"titles": 5}
        first = mv.home()
        mv._home_hit = (time.time() - 3600, first, 5)        # expired
        again = mv.home()
        self.assertIs(again, first)                            # answered at once with the old copy
        for _ in range(50):
            if len(calls) == 2 and not getattr(mv, "_home_busy", False):
                break
            time.sleep(0.02)
        self.assertEqual(len(calls), 2)
        self.assertEqual(mv.home()["n"], 2)                    # the next open gets the fresh one


if __name__ == "__main__":
    unittest.main()
