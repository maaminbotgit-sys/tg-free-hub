"""2.47.2: the tests run in parallel when the whole folder is discovered.

`python -m unittest discover -s tests` (the check the bot runs before it moves to a new version, with a 10-minute limit)
used to run more than 1,100 tests one after another; on a busy server that took longer than the limit. Discovery now
hands the test files to several worker processes at once (one per core, up to 8), each running its share with plain
unittest, and reports the total in the usual "Ran N tests ... OK / FAILED" form, the failures with their names.

* HUB_TESTS_SERIAL=1: the old way, one process, every test reported on its own.
* Running one file or one test (python -m unittest tests.test_x) is not affected.
* A share that does not finish within 8 minutes is stopped and named, so the 10-minute limit never cuts the report off.
"""
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
DEADLINE = 480


def _workers(n_files: int) -> int:
    try:
        n = int(os.environ.get("HUB_TEST_WORKERS", "0") or 0)
    except ValueError:
        n = 0
    return max(1, min(n_files, n or min(8, os.cpu_count() or 2)))


def _shares(files: list[str], n: int) -> list[list[str]]:
    """2.47.4: alphabetical slices of about the same size (file sizes stand in for run time). Each worker runs its files
    in the same order as the one-process run, so a test that leaves something behind for the next file in line does
    so exactly as before; only the start of each slice is fresh."""
    files = sorted(files)
    size = {f: max(1, os.path.getsize(os.path.join(HERE, f))) for f in files}
    total = sum(size.values())
    shares: list[list[str]] = [[]]
    acc = 0
    for f in files:
        if shares[-1] and len(shares) < n and acc >= total * len(shares) / n:
            shares.append([])
        shares[-1].append(f)
        acc += size[f]
    return [s for s in shares if s]


class Parallel(unittest.TestCase):
    pattern = "test_*.py"

    def test_all(self):
        import fnmatch
        files = sorted(f for f in os.listdir(HERE) if fnmatch.fnmatch(f, self.pattern) and f.endswith(".py"))
        shares = _shares(files, _workers(len(files)))
        env = dict(os.environ, HUB_TESTS_WORKER="1", PYTHONPATH=os.pathsep.join(p for p in (TOP, os.environ.get("PYTHONPATH", "")) if p))
        t0 = time.monotonic()
        procs = []
        for share in shares:
            out = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
            args = [sys.executable, "-m", "unittest"] + ["tests." + f[:-3] for f in share]
            procs.append((share, out, subprocess.Popen(args, cwd=TOP, env=env, stdout=out, stderr=subprocess.STDOUT)))
        ran = failures = errors = skipped = 0
        bad, late = [], []
        for share, out, p in procs:
            try:
                p.wait(timeout=max(1.0, DEADLINE - (time.monotonic() - t0)))
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                late.append(share)
            out.seek(0)
            text = out.read()
            out.close()
            m = re.findall(r"^Ran (\d+) tests?", text, re.M)
            ran += int(m[-1]) if m else 0
            f = re.search(r"FAILED \(([^)]*)\)", text)
            if f:
                failures += sum(int(x) for x in re.findall(r"failures=(\d+)", f.group(1)))
                errors += sum(int(x) for x in re.findall(r"errors=(\d+)", f.group(1)))
            s = re.search(r"skipped=(\d+)", text)
            skipped += int(s.group(1)) if s else 0
            if p.returncode != 0 and share not in late:
                bad.append((share, text))
        took = time.monotonic() - t0
        ok = not bad and not late
        parts = [f"failures={failures}" if failures else "", f"errors={errors}" if errors else "",
                 f"skipped={skipped}" if skipped else ""]
        tail = ", ".join(p for p in parts if p)
        verdict = ("OK" + (f" ({tail})" if tail else "")) if ok else f"FAILED ({tail or 'errors=1'})"
        sys.stdout.write(f"Ran {ran} tests in {took:.1f}s ({len(shares)} workers)\n\n{verdict}\n")
        for share, text in bad:
            sys.stdout.write("\n" + "=" * 70 + "\n" + " ".join(share) + "\n" + text[-6000:])
        for share in late:
            sys.stdout.write(f"\nERROR: did not finish within {DEADLINE}s (tests.parallel)\n{' '.join(share)}\n")
        sys.stdout.flush()
        if not ok:
            names = sorted({f for share, _ in bad for f in share} | {f for share in late for f in share})
            self.fail("tests failed in: " + ", ".join(names))


def load_tests(loader, standard_tests, pattern):
    if os.environ.get("HUB_TESTS_SERIAL") or os.environ.get("HUB_TESTS_WORKER"):
        return loader.discover(start_dir=HERE, pattern=pattern or "test_*.py", top_level_dir=TOP)   # not Parallel itself
    Parallel.pattern = pattern or "test_*.py"
    return unittest.TestSuite([Parallel("test_all")])
