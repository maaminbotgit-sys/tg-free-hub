"""2.47.2: the whole folder runs in parallel (tests/__init__.py load_tests), and the report keeps the form the bot's
update check reads ("Ran N tests ... OK / FAILED", the failures by name); the check itself waits 15 minutes."""
import os
import sys
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()


class ParallelTests(unittest.TestCase):
    def test_shares_are_balanced_and_complete(self):
        import tests as T
        files = sorted(f for f in os.listdir(T.HERE) if f.startswith("test_") and f.endswith(".py"))
        shares = T._shares(files, 8)
        self.assertEqual([f for s in shares for f in s], files)                # every file, once, in order (2.47.4)
        self.assertLessEqual(len(shares), 8)
        sizes = [sum(os.path.getsize(os.path.join(T.HERE, f)) for f in s) for s in shares]
        self.assertLess(max(sizes), 2 * (sum(sizes) / len(sizes)) + max(os.path.getsize(os.path.join(T.HERE, f)) for f in files))

    def test_workers(self):
        from unittest import mock

        import tests as T
        with mock.patch.dict(os.environ, {"HUB_TEST_WORKERS": ""}):
            self.assertEqual(T._workers(3), min(3, min(8, os.cpu_count() or 2)))
            self.assertLessEqual(T._workers(100), 8)
        with mock.patch.dict(os.environ, {"HUB_TEST_WORKERS": "5"}):
            self.assertEqual(T._workers(100), 5)

    def test_the_report_is_read_by_the_update_check(self):
        from app.updater import _test_summary
        self.assertEqual(_test_summary("Ran 1172 tests in 95.4s (8 workers)\n\nOK (skipped=1)\n"), "1172 בדיקות, OK")
        out = ("Ran 1172 tests in 95.4s (8 workers)\n\nFAILED (failures=1)\n\n====\n"
               "FAIL: test_x (tests.test_mod.Cls.test_x)\n")
        self.assertIn("נכשלו: test_x", _test_summary(out))

    def test_the_check_waits_longer(self):
        import inspect

        from app import updater
        self.assertIn("stage, 900, env)", inspect.getsource(updater.Updater.run_tests))


if __name__ == "__main__":
    unittest.main()
