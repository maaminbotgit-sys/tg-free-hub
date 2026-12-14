"""Names used by the APK factory: repo name, Android package id, versions and file names.

Template (fixed, so every app looks the same on GitHub):
  repo     apk-<slug>                      e.g. apk-my-shop
  tag      v<major>.<minor>.<patch>         first build v1.0.0, every upgrade +1 on the last number
  asset    apk-<slug>-v1.0.1.apk            the file attached to the GitHub release (ASCII only)
  file     <app name>-v1.0.1.apk            the file you get in Telegram (keeps the Hebrew name)
"""
import re

REPO_PREFIX = "apk-"
FIRST_VERSION = "1.0.0"

_HEB = {
    "א": "a", "ב": "b", "ג": "g", "ד": "d", "ה": "h", "ו": "v", "ז": "z", "ח": "ch", "ט": "t", "י": "y",
    "כ": "k", "ך": "k", "ל": "l", "מ": "m", "ם": "m", "נ": "n", "ן": "n", "ס": "s", "ע": "a", "פ": "p",
    "ף": "f", "צ": "tz", "ץ": "tz", "ק": "k", "ר": "r", "ש": "sh", "ת": "t",
}
# words that cannot be a part of a Java package name
_JAVA_WORDS = set("""abstract assert boolean break byte case catch char class const continue default do double else enum
extends final finally float for goto if implements import instanceof int interface long native new package private
protected public return short static strictfp super switch synchronized this throw throws transient try void volatile
while true false null var record yield""".split())


def slugify(name: str, max_len: int = 40) -> str:
    """'החנות שלי' -> 'hchnvt-shly', 'My Shop!' -> 'my-shop'. Never empty."""
    out = []
    for ch in (name or "").strip().lower():
        if ch in _HEB:
            out.append(_HEB[ch])
        elif ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append("-")
    slug = re.sub(r"-+", "-", "".join(out)).strip("-")[:max_len].strip("-")
    return slug or "app"


def clean_slug(text: str) -> str:
    """A repo name the user typed: only a-z 0-9 and '-', without the apk- prefix."""
    s = (text or "").strip().lower()
    if s.startswith(REPO_PREFIX):
        s = s[len(REPO_PREFIX):]
    return slugify(s)


def repo_name(slug: str) -> str:
    return REPO_PREFIX + slug


def _pkg_part(text: str, fallback: str) -> str:
    p = re.sub(r"[^a-z0-9_]", "", (text or "").lower().replace("-", ""))
    if not p:
        p = fallback
    if p[0].isdigit():
        p = fallback[0] + p
    if p in _JAVA_WORDS:
        p += "_" + fallback
    return p[:30]


def package_id(owner: str, slug: str) -> str:
    """com.<github user>.<app>  - fixed forever: Android treats a new package id as a different app."""
    return f"com.{_pkg_part(owner, 'user')}.{_pkg_part(slug, 'app')}"


PACKAGE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


def parse_version(v: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (v or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (1, 0, 0)


def next_version(current: str) -> str:
    """'' -> 1.0.0 (first build) ; 1.0.4 -> 1.0.5"""
    if not current:
        return FIRST_VERSION
    a, b, c = parse_version(current)
    return f"{a}.{b}.{c + 1}"


def tag(version: str) -> str:
    return "v" + version


def asset_name(slug: str, version: str) -> str:
    return f"{repo_name(slug)}-v{version}.apk"


def file_name(app_name: str, version: str) -> str:
    """The name of the file sent in Telegram: the app's own name (Hebrew is fine), spaces become '-'."""
    base = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "", (app_name or "app")).strip()
    base = re.sub(r"\s+", "-", base)[:60] or "app"
    return f"{base}-v{version}.apk"
