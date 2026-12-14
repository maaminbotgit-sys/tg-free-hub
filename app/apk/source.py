"""The code an app is built from: a zip you send, or files the AI wrote.

Everything happens in memory. A zip is read with zipfile and never extracted to the server's disk, and nothing
from it is executed here: the files are only pushed to your GitHub repo, and GitHub's machines build them.
"""
import io
import re
import stat
import zipfile


class SourceError(Exception):
    pass


MAX_ZIP = 20 * 2**20            # Telegram lets a bot download files up to 20MB
MAX_TOTAL = 150 * 2**20         # unpacked size
MAX_FILE = 50 * 2**20           # GitHub refuses files above 100MB; keep a margin
MAX_FILES = 2000
SKIP_DIRS = {"node_modules", ".git", ".gradle", ".idea", "build", "__MACOSX", ".dart_tool", ".cxx", ".externalNativeBuild",
             ".vscode", "captures", ".kotlin"}
SKIP_FILES = {".DS_Store", "Thumbs.db", "local.properties"}
SKIP_EXT = (".apk", ".aab", ".keystore", ".jks", ".p12", ".iml")
# files the factory owns inside every repo: the AI and uploads never write them
MANAGED = (".github/", "app.json", "tools/apply_assets.py", ".apk/")
MANAGED_WEB = MANAGED + ("icons/", "package.json", "package-lock.json", "capacitor.config.json", ".gitignore")
TEXT_EXT = (".html", ".htm", ".css", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".json", ".xml", ".kt", ".kts", ".java",
            ".gradle", ".properties", ".md", ".txt", ".svg", ".pro", ".toml", ".yml", ".yaml", ".webmanifest", ".vue")


def is_managed(path: str, web: bool = False) -> bool:
    return any(path == m or path.startswith(m) for m in (MANAGED_WEB if web else MANAGED))


def safe_path(path: str) -> str | None:
    """A clean relative path, or None for anything that could escape the project (../, absolute, drive letters)."""
    p = (path or "").replace("\\", "/").strip()
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p) or "\x00" in p:
        return None
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or any(x == ".." for x in parts):
        return None
    return "/".join(parts)


def read_zip(data: bytes) -> dict[str, bytes]:
    """{relative path: content}. Refuses the whole zip if any entry tries to leave its folder."""
    if len(data) > MAX_ZIP:
        raise SourceError("קובץ ה-zip גדול מ-20MB. טלגרם לא מאפשרת לבוט להוריד קובץ גדול יותר.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise SourceError("זה לא קובץ zip תקין.") from None
    files: dict[str, bytes] = {}
    total = 0
    for info in z.infolist():
        if info.is_dir():
            continue
        path = safe_path(info.filename)
        if path is None:
            raise SourceError(f"בקובץ יש נתיב לא בטוח ({info.filename[:60]}). לא השתמשתי בקובץ הזה.")
        if stat.S_ISLNK(info.external_attr >> 16):
            continue                                   # symlinks are skipped
        parts = path.split("/")
        if any(p in SKIP_DIRS for p in parts[:-1]) or parts[-1] in SKIP_FILES or path.lower().endswith(SKIP_EXT):
            continue
        if info.file_size > MAX_FILE:
            raise SourceError(f"הקובץ {path[:60]} גדול מ-50MB. GitHub לא מקבל קבצים כאלה.")
        total += info.file_size
        if total > MAX_TOTAL:
            raise SourceError("התוכן של ה-zip גדול מ-150MB אחרי פתיחה.")
        if len(files) >= MAX_FILES:
            raise SourceError(f"יש בקובץ יותר מ-{MAX_FILES} קבצים. מחק תיקיות מיותרות (node_modules, build) ונסה שוב.")
        with z.open(info) as f:
            body = f.read(MAX_FILE + 1)
        if len(body) > MAX_FILE:
            raise SourceError(f"הקובץ {path[:60]} גדול מ-50MB.")
        files[path] = body
    if not files:
        raise SourceError("ה-zip ריק.")
    return strip_root(files)


def strip_root(files: dict[str, bytes]) -> dict[str, bytes]:
    """my-app/index.html, my-app/css/a.css -> index.html, css/a.css (a single top folder is removed)."""
    while True:
        tops = {p.split("/", 1)[0] for p in files}
        if len(tops) != 1 or not all("/" in p for p in files):
            return files
        files = {p.split("/", 1)[1]: b for p, b in files.items()}


def detect(files: dict[str, bytes]) -> tuple[str, dict[str, bytes]]:
    """('native', files) for an Android Studio project, ('web', www files) for a website. Raises SourceError."""
    names = set(files)
    if names & {"settings.gradle", "settings.gradle.kts"}:
        return "native", {p: b for p, b in files.items() if not is_managed(p)}
    if any(p.endswith(("/build.gradle", "/build.gradle.kts")) for p in names) and \
            any(p.endswith("AndroidManifest.xml") for p in names):
        raise SourceError("זה נראה כמו פרויקט אנדרואיד, אבל חסר קובץ settings.gradle בתיקייה הראשית. "
                          "דחוס את התיקייה הראשית של הפרויקט (זו שיש בה settings.gradle) ושלח שוב.")
    idx = sorted((p for p in names if p.lower().endswith("index.html")), key=lambda p: (p.count("/"), len(p)))
    if not idx:
        raise SourceError("לא מצאתי בקובץ index.html (לאתר) או settings.gradle (לפרויקט אנדרואיד).")
    root = idx[0][: -len("index.html")]
    web = {p[len(root):]: b for p, b in files.items() if p.startswith(root)}
    if "index.html" not in web:                       # Index.html -> index.html
        web["index.html"] = web.pop(idx[0][len(root):])
    return "web", web


def is_text(path: str, body: bytes | None = None) -> bool:
    if path.lower().endswith(TEXT_EXT) or path.lower() in ("gradlew", "dockerfile", "license"):
        if body is None:
            return True
        try:
            body.decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False
    return False


# ------------------------------------------------------------------ files written by the AI
_BLOCK = re.compile(r"^===\s*FILE:\s*(.+?)\s*===[ \t]*\r?\n(.*?)\r?\n===\s*END FILE\s*===", re.S | re.M)
_DELETE = re.compile(r"^===\s*DELETE:\s*(.+?)\s*===", re.M)
_NOTE = re.compile(r"^===\s*NOTE\s*===[ \t]*\r?\n(.+?)(?:\r?\n===|\Z)", re.S | re.M)
_FENCE = re.compile(r"^\s*```[\w+-]*\s*\n(.*?)\n\s*```\s*$", re.S)


def parse_blocks(text: str, allowed=None) -> tuple[dict[str, bytes], set[str], str]:
    """AI output -> (files, deleted paths, note). allowed(path) -> bool limits where the AI may write."""
    files: dict[str, bytes] = {}
    for m in _BLOCK.finditer(text or ""):
        path = safe_path(m.group(1).strip("`'\" "))
        if path is None or is_managed(path) or (allowed and not allowed(path)):
            continue
        body = m.group(2)
        f = _FENCE.match(body)
        if f:
            body = f.group(1)
        files[path] = body.encode("utf-8")
    deleted = set()
    for m in _DELETE.finditer(text or ""):
        path = safe_path(m.group(1).strip("`'\" "))
        if path and not is_managed(path) and (not allowed or allowed(path)):
            deleted.add(path)
    nm = _NOTE.search(text or "")
    note = re.sub(r"\s+", " ", nm.group(1)).strip()[:300] if nm else ""
    return files, deleted - set(files), note
