"""Where the tests run: the whole project, or a version installed from Telegram (/update).

An update from the bot installs only part of the project into data/releases/<version>/ (see app/updater.py), so the
checks of files that stay outside it (Makefile, .github, and before 2.29.0 also scripts/ and the guides) are skipped there."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def staged() -> bool:
    return not os.path.exists(os.path.join(ROOT, "Makefile"))


def has(*paths: str) -> bool:
    return all(os.path.exists(os.path.join(ROOT, p)) for p in paths)
