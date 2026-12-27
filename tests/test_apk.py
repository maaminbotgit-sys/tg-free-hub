"""Version 2.1.0: the APK factory (GitHub token, new apps from a site / zip / description, upgrades, builds)."""
import asyncio
import base64
import ctypes
import ctypes.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from types import SimpleNamespace

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from PIL import Image  # noqa: E402

from app.ai.router import AIRouter  # noqa: E402
from app.apk import ApkError, naming, sealed, template  # noqa: E402
from app.apk import keystore as K  # noqa: E402
from app.apk.factory import excerpt, hint  # noqa: E402
from app.apk.source import SourceError, detect, parse_blocks, read_zip  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import DB  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.remote import redact  # noqa: E402
from tests.fake_github import FakeGitHub  # noqa: E402
from tests.test_core import FakeClient  # noqa: E402

TOKEN = "ghp_" + "a" * 36


def run(c):
    return asyncio.run(c)


def zip_of(files: dict, extra_info=None) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for p, data in files.items():
            z.writestr(p, data)
        for info, data in (extra_info or []):
            z.writestr(info, data)
    return b.getvalue()


def libsodium():
    name = ctypes.util.find_library("sodium") or "libsodium.so.23"
    try:
        lib = ctypes.CDLL(name)
        lib.sodium_init()
        return lib
    except OSError:
        return None


class FakeTG:
    def __init__(self):
        self.sent, self.calls, self.docs = [], [], []
        self.downloads: dict[str, bytes] = {}
        self._n = 100

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        self._n += 1
        return {"message_id": self._n}

    async def call(self, method, **p):
        self.calls.append((method, p))
        return {"message_id": 1}

    async def send_document_bytes(self, chat_id, filename, data, caption="", reply_markup=None):
        self.docs.append({"chat": chat_id, "name": filename, "data": data, "caption": caption, "kb": reply_markup})

    async def download(self, file_id):
        return self.downloads[file_id]


class FakeAI:
    """Stands in for router.chat: answers by the system prompt."""

    def __init__(self):
        self.answers: dict[str, list[str]] = {"write": [], "edit": [], "fix": [], "pick": [], "explain": []}
        self.seen: list[dict] = []

    async def chat(self, messages, system="", max_tokens=1024, task=None, prefer=None, timeout=None, **kw):
        kind = ("write" if "complete, polished mobile apps" in system else "edit" if "changing an existing app" in system
                else "fix" if "fix Android" in system else "pick" if "choose which files" in system else "explain")
        self.seen.append({"kind": kind, "prompt": messages[-1]["content"], "timeout": timeout, "max_tokens": max_tokens})
        q = self.answers[kind]
        return SimpleNamespace(text=q.pop(0) if q else "")


def make(admin=1, **sk):
    s = Settings(bot_token="1:T", admin_ids={admin}, allowed_ids={2}, secret_key="k", **sk)
    db = DB(":memory:")
    tg = FakeTG()
    hub = Hub(s, db, tg, AIRouter(db, "k", FakeClient([]), 5))
    gh = FakeGitHub()
    hub.apk._http = gh
    ai = FakeAI()
    hub.router.chat = ai.chat
    return hub, tg, gh, ai


def connect(hub, uid=1):
    return run(hub.apk.connect(uid, TOKEN))


HTML_APP = ("=== FILE: www/index.html ===\n<!doctype html><html lang=\"he\" dir=\"rtl\"><body>רשימת קניות</body></html>\n"
            "=== END FILE ===\n=== FILE: www/app.js ===\nconsole.log(1)\n=== END FILE ===\n=== NOTE ===\nאפליקציית קניות\n")


# =============================================================================== names
class NamingTests(unittest.TestCase):
    def test_slug_package_versions_and_file_names(self):
        self.assertEqual(naming.slugify("My Shop!"), "my-shop")
        self.assertEqual(naming.slugify("חנות"), "chnvt")
        self.assertEqual(naming.slugify("???"), "app")
        self.assertEqual(naming.clean_slug("apk-Cool App"), "cool-app")
        self.assertEqual(naming.repo_name("my-shop"), "apk-my-shop")
        for owner, slug in (("Octo-Cat", "my-shop"), ("123x", "9lives"), ("a", "class"), ("", "")):
            self.assertRegex(naming.package_id(owner, slug), naming.PACKAGE_RE)
        self.assertEqual(naming.package_id("Octo", "my-shop"), "com.octo.myshop")
        self.assertEqual((naming.next_version(""), naming.next_version("1.0.4"), naming.next_version("v2.3.9")),
                         ("1.0.0", "1.0.5", "2.3.10"))
        self.assertEqual(naming.asset_name("my-shop", "1.0.1"), "apk-my-shop-v1.0.1.apk")
        self.assertEqual(naming.file_name("רשימת קניות", "1.0.1"), "רשימת-קניות-v1.0.1.apk")
        self.assertEqual(naming.file_name('a/b:c"', "1.0.0"), "abc-v1.0.0.apk")


# =============================================================================== zip and AI files
class SourceTests(unittest.TestCase):
    def test_zip_web_project_is_found_under_its_folder(self):
        data = zip_of({"site/index.html": "<html>", "site/css/a.css": "b{}", "site/node_modules/x.js": "x",
                       "site/.DS_Store": "x", "site/old.apk": "x"})
        mode, files = detect(read_zip(data))
        self.assertEqual(mode, "web")
        self.assertEqual(set(files), {"index.html", "css/a.css"})

    def test_zip_native_project_and_missing_settings_gradle(self):
        mode, files = detect(read_zip(zip_of({"proj/settings.gradle": "include ':app'", "proj/app/build.gradle": "x",
                                              "proj/app/build/out.txt": "skip", "proj/.github/workflows/ci.yml": "x",
                                              "proj/gradlew": "#!/bin/sh"})))
        self.assertEqual(mode, "native")
        self.assertEqual(set(files), {"settings.gradle", "app/build.gradle", "gradlew"})
        with self.assertRaises(SourceError):
            detect(read_zip(zip_of({"app/build.gradle": "x", "app/src/main/AndroidManifest.xml": "<manifest/>"})))
        with self.assertRaises(SourceError):
            detect(read_zip(zip_of({"readme.txt": "nothing"})))

    def test_zip_that_tries_to_escape_is_refused_and_links_are_skipped(self):
        with self.assertRaises(SourceError):
            read_zip(zip_of({"../../etc/evil": "x", "index.html": "<html>"}))
        with self.assertRaises(SourceError):
            read_zip(zip_of({"/abs/path": "x"}))
        link = zipfile.ZipInfo("link")
        link.external_attr = (0o120777 << 16)
        files = read_zip(zip_of({"index.html": "<html>"}, [(link, "/etc/passwd")]))
        self.assertEqual(set(files), {"index.html"})
        with self.assertRaises(SourceError):
            read_zip(b"not a zip")

    def test_ai_blocks_parser(self):
        text = ("intro\n=== FILE: www/index.html ===\n```html\n<p>hi</p>\n```\n=== END FILE ===\n"
                "=== FILE: .github/workflows/x.yml ===\nevil\n=== END FILE ===\n"
                "=== FILE: ../escape.txt ===\nx\n=== END FILE ===\n"
                "=== FILE: other.txt ===\nx\n=== END FILE ===\n"
                "=== DELETE: www/old.js ===\n=== NOTE ===\nהוספתי כותרת\n")
        files, deleted, note = parse_blocks(text, allowed=lambda p: p.startswith("www/"))
        self.assertEqual(files, {"www/index.html": b"<p>hi</p>"})
        self.assertEqual(deleted, {"www/old.js"})
        self.assertEqual(note, "הוספתי כותרת")


# =============================================================================== crypto
class CryptoTests(unittest.TestCase):
    def test_sealed_box_opens_with_real_libsodium(self):
        lib = libsodium()
        if not lib:
            self.skipTest("libsodium not installed")
        pk, sk = ctypes.create_string_buffer(32), ctypes.create_string_buffer(32)
        lib.crypto_box_keypair(pk, sk)
        for msg in (b"", b"x", os.urandom(5000)):
            c = base64.b64decode(sealed.encrypt_secret(base64.b64encode(pk.raw).decode(), msg.decode("latin1")))
            out = ctypes.create_string_buffer(max(1, len(c)))
            self.assertEqual(lib.crypto_box_seal_open(out, c, ctypes.c_ulonglong(len(c)), pk, sk), 0)
            self.assertEqual(out.raw[:len(c) - 48].decode("utf-8").encode("latin1"), msg)

    def test_keystore_is_valid_pkcs12_that_java_reads(self):
        ks = K.make("אפליקציה")
        self.assertTrue(K.check(ks))
        self.assertFalse(K.check(dict(ks, password="wrong")))
        if not shutil.which("keytool"):
            self.skipTest("no keytool")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "k.p12")
            open(p, "wb").write(base64.b64decode(ks["b64"]))
            out = subprocess.run(["keytool", "-list", "-storetype", "PKCS12", "-keystore", p, "-storepass",
                                  ks["password"]], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("upload", out.stdout)


# =============================================================================== repo files
class TemplateTests(unittest.TestCase):
    def test_workflow_is_valid_yaml_with_the_dispatch_input(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        wf = yaml.safe_load(template.WORKFLOW)
        on = wf.get("on") or wf.get(True)
        self.assertIn("request_id", on["workflow_dispatch"]["inputs"])
        self.assertEqual(wf["run-name"], "${{ inputs.request_id }}")
        names = [s.get("name") for s in wf["jobs"]["build"]["steps"]]
        for n in ("Signing key", "Capacitor project", "Build", "Sign check", "Release"):
            self.assertIn(n, names)
        compile(template.APPLY_ASSETS, "apply_assets.py", "exec")

    def test_managed_files_and_capacitor_config(self):
        app = {"name": "החנות של דני", "slug": "shop", "mode": "url", "url": "https://shop.example.com/x",
               "package": "com.octo.shop", "color": "#0F766E", "asset": "apk-shop-v1.0.0.apk", "java": ""}
        files = template.managed_files(app, "1.0.0", 1, "first")
        meta = json.loads(files["app.json"])
        self.assertEqual((meta["version"], meta["build"], meta["java"], meta["factory"]), ("1.0.0", 1, "21", 1))
        cap = json.loads(files["capacitor.config.json"])
        self.assertEqual(cap["server"]["url"], "https://shop.example.com/x")
        self.assertFalse(cap["server"]["cleartext"])
        self.assertIn("shop.example.com", cap["server"]["allowNavigation"])
        self.assertIn("@capacitor/app", json.loads(files["package.json"])["dependencies"])
        native = template.managed_files(dict(app, mode="native", java="21"), "1.0.0", 1, "")
        self.assertNotIn("package.json", native)
        self.assertEqual(json.loads(native["app.json"])["java"], "21")

    def test_url_pages_escape_the_address(self):
        pages = template.url_pages({"name": "<b>", "color": "#000000", "url": 'https://x.example/?q="a"</script>'})
        idx = pages["www/index.html"].decode()
        self.assertNotIn('"a"</script>', idx)
        self.assertIn("&lt;b&gt;", idx)
        self.assertIn("אין חיבור", pages["www/offline.html"].decode())

    def test_icons(self):
        ic, fg = template.make_icons("חנות", "#0F766E")
        self.assertEqual(Image.open(io.BytesIO(ic)).size, (1024, 1024))
        self.assertEqual(Image.open(io.BytesIO(fg)).mode, "RGBA")
        photo = io.BytesIO()
        Image.new("RGB", (300, 200), (200, 10, 10)).save(photo, "JPEG")
        ic2, _fg2, color = template.icons_from_photo(photo.getvalue())
        self.assertEqual(Image.open(io.BytesIO(ic2)).size, (1024, 1024))
        self.assertTrue(color.startswith("#C") or color.startswith("#D"), color)
        with self.assertRaises(ValueError):
            template.icons_from_photo(b"nope")

    def test_apply_assets_script_on_a_capacitor_like_project(self):
        with tempfile.TemporaryDirectory() as root:
            res = os.path.join(root, "android", "app", "src", "main", "res")
            for d in ("drawable", "drawable-port-hdpi", "values", "mipmap-hdpi"):
                os.makedirs(os.path.join(res, d))
            Image.new("RGB", (480, 320), "white").save(os.path.join(res, "drawable", "splash.png"))
            Image.new("RGB", (480, 800), "white").save(os.path.join(res, "drawable-port-hdpi", "splash.png"))
            open(os.path.join(res, "values", "strings.xml"), "w").write(
                '<resources><string name="app_name">x</string><string name="title_activity_main">x</string></resources>')
            open(os.path.join(res, "values", "ic_launcher_background.xml"), "w").write(
                '<resources><color name="ic_launcher_background">#FFFFFF</color></resources>')
            open(os.path.join(root, "android", "app", "build.gradle"), "w").write(
                'defaultConfig {\n versionCode 1\n versionName "1.0"\n}')
            app = {"name": "ג'ימי & \"שות'\"", "slug": "jimmy", "mode": "web", "url": "", "package": "com.o.jimmy",
                   "color": "#BE123C", "asset": "apk-jimmy-v1.0.3.apk"}
            for p, b in template.managed_files(app, "1.0.3", 4, "").items():
                os.makedirs(os.path.dirname(os.path.join(root, p)) or root, exist_ok=True)
                open(os.path.join(root, p), "wb").write(b)
            ic, fg = template.make_icons("ג", "#BE123C")
            os.makedirs(os.path.join(root, "icons"))
            open(os.path.join(root, "icons", "icon.png"), "wb").write(ic)
            open(os.path.join(root, "icons", "foreground.png"), "wb").write(fg)
            out = subprocess.run([sys.executable, os.path.join(root, "tools", "apply_assets.py")], capture_output=True,
                                 text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(Image.open(os.path.join(res, "mipmap-xxxhdpi", "ic_launcher.png")).size, (192, 192))
            self.assertEqual(Image.open(os.path.join(res, "mipmap-mdpi", "ic_launcher_foreground.png")).size, (108, 108))
            self.assertEqual(Image.open(os.path.join(res, "drawable-port-hdpi", "splash.png")).size, (480, 800))
            self.assertEqual(Image.open(os.path.join(res, "drawable", "splash.png")).getpixel((2, 2)), (190, 18, 60))
            strings = open(os.path.join(res, "values", "strings.xml"), encoding="utf-8").read()
            self.assertIn("ג\\'ימי &amp; \\\"שות\\'\\\"", strings)
            self.assertIn("#BE123C", open(os.path.join(res, "values", "ic_launcher_background.xml")).read())
            gradle = open(os.path.join(root, "android", "app", "build.gradle")).read()
            self.assertIn("versionCode 4", gradle)
            self.assertIn('versionName "1.0.3"', gradle)
            self.assertTrue(os.path.exists(os.path.join(res, "mipmap-anydpi-v26", "ic_launcher.xml")))


# =============================================================================== the factory
class FactoryTests(unittest.TestCase):
    def test_token_is_checked_and_stored_encrypted(self):
        hub, tg, gh, ai = make()
        with self.assertRaises(ApkError):
            run(hub.apk.connect(1, "hello"))
        with self.assertRaises(ApkError):                      # well-formed but rejected by GitHub (401)
            run(hub.apk.connect(1, "ghp_" + "b" * 36))
        me = connect(hub)
        self.assertEqual(me["login"], "octo")
        raw = hub.db.meta_get("gh_token:1")
        self.assertNotIn(TOKEN, raw)
        self.assertEqual(hub.apk.token(1), TOKEN)
        self.assertNotIn(TOKEN, redact(f"token {TOKEN} and github_pat_{'c' * 40}"))
        hub.apk.disconnect(1)
        self.assertEqual(hub.apk.token(1), "")

    def test_new_app_from_a_website_builds_and_the_apk_arrives(self):
        hub, tg, gh, ai = make()
        lib = libsodium()
        if lib:
            pk, sk = ctypes.create_string_buffer(32), ctypes.create_string_buffer(32)
            lib.crypto_box_keypair(pk, sk)
            gh.public_key = pk.raw
        connect(hub)
        b = run(hub.apk.create(1, "החנות שלי", "url", url="shop.example.com"))
        full = "octo/apk-hchnvt-shly"
        self.assertIn(full, gh.repos)
        self.assertTrue(gh.repos[full]["private"])
        files = gh.files(full)
        for p in (".github/workflows/build.yml", "app.json", "capacitor.config.json", "package.json", "www/index.html",
                  "www/offline.html", "icons/icon.png", "icons/foreground.png", "tools/apply_assets.py", ".apk/notes.md"):
            self.assertIn(p, files)
        meta = json.loads(files["app.json"])
        self.assertEqual((meta["version"], meta["build"], meta["asset"], meta["package"]),
                         ("1.0.0", 1, "apk-hchnvt-shly-v1.0.0.apk", "com.octo.hchnvtshly"))
        self.assertEqual(json.loads(files["capacitor.config.json"])["server"]["url"], "https://shop.example.com")
        self.assertEqual(set(gh.repos[full]["secrets"]),
                         {"ANDROID_KEYSTORE", "ANDROID_KEYSTORE_PASSWORD", "ANDROID_KEY_ALIAS"})
        if lib:                                               # the secret GitHub stores is the real keystore
            c = base64.b64decode(gh.repos[full]["secrets"]["ANDROID_KEYSTORE_PASSWORD"])
            out = ctypes.create_string_buffer(len(c))
            self.assertEqual(lib.crypto_box_seal_open(out, c, ctypes.c_ulonglong(len(c)), pk, sk), 0)
            row = hub.db.one("SELECT * FROM apk_apps")
            self.assertEqual(out.raw[:len(c) - 48].decode(), hub.apk._signing(row)["password"])
        self.assertEqual((b["version"], b["status"]), ("1.0.0", "queued"))
        self.assertEqual(gh.runs(full)[0]["display_title"], b["request_id"])
        run(hub.apk.tick())                                   # the run is found
        self.assertEqual(hub.db.one("SELECT status FROM apk_builds")["status"], "running")
        gh.finish(full, success=True, apk_size=3000)
        run(hub.apk.tick())
        self.assertEqual(len(tg.docs), 1)
        d = tg.docs[0]
        self.assertEqual(d["name"], "החנות-שלי-v1.0.0.apk")
        self.assertEqual(len(d["data"]), 3000)
        self.assertIn("✅ החנות שלי v1.0.0 מוכנה", d["caption"])
        app = hub.db.one("SELECT * FROM apk_apps")
        self.assertEqual((app["version"], app["status"], app["pending"]), ("1.0.0", "ok", ""))

    def test_upgrade_by_description_bumps_version_and_keeps_the_key(self):
        hub, tg, gh, ai = make()
        connect(hub)
        ai.answers["write"].append(HTML_APP)
        b = run(hub.apk.create(1, "קניות", "ai", description="רשימת קניות משפחתית עם קטגוריות"))
        full = "octo/apk-knyvt"
        self.assertIn("www/app.js", gh.files(full))
        self.assertEqual(ai.seen[0]["timeout"], 300)
        gh.finish(full)
        run(hub.apk.tick())
        secrets_before = dict(gh.repos[full]["secrets"])
        ai.answers["edit"].append("=== FILE: www/index.html ===\n<html>חדש</html>\n=== END FILE ===\n"
                                  "=== DELETE: www/app.js ===\n=== NOTE ===\nעיצוב חדש\n")
        b2 = run(hub.apk.upgrade(1, b["app_id"], "ai", request="עיצוב חדש וכהה"))
        files = gh.files(full)
        self.assertEqual(files["www/index.html"], "<html>חדש</html>".encode())
        self.assertNotIn("www/app.js", files)
        meta = json.loads(files["app.json"])
        self.assertEqual((b2["version"], meta["version"], meta["build"]), ("1.0.1", "1.0.1", 2))
        self.assertEqual(files[".apk/notes.md"].decode().strip(), "עיצוב חדש")
        self.assertEqual(gh.repos[full]["secrets"], secrets_before)        # same signing key
        with self.assertRaises(ApkError):                                  # one build at a time
            run(hub.apk.upgrade(1, b["app_id"], "rebuild"))

    def test_failed_build_is_explained_and_auto_fix_rebuilds_the_same_version(self):
        hub, tg, gh, ai = make()
        connect(hub)
        b = run(hub.apk.create(1, "Notes", "url", url="https://notes.example.com"))
        full = "octo/apk-notes"
        gh.finish(full, success=False, log="MainActivity.java:12: error: cannot find symbol")
        run(hub.apk.tick())
        build = hub.db.one("SELECT * FROM apk_builds WHERE id=?", (b["id"],))
        self.assertEqual(build["status"], "failed")
        self.assertIn("הידור האפליקציה נכשל", build["error"])
        self.assertIn("שגיאה בקוד", build["error"])
        self.assertIn("cannot find symbol", build["log_tail"])
        msg = tg.sent[-1]
        self.assertIn("נכשלה", msg[1])
        buttons = [x["callback_data"] for row in msg[2]["reply_markup"]["inline_keyboard"] for x in row if "callback_data" in x]
        self.assertIn(f"ak:fix:{b['id']}", buttons)
        ai.answers["fix"].append("=== FILE: www/index.html ===\n<html>fixed</html>\n=== END FILE ===\n=== NOTE ===\nתיקנתי\n")
        b2 = run(hub.apk.fix(1, b["id"]))
        self.assertEqual((b2["version"], b2["kind"], b2["code"]), ("1.0.0", "fix", 2))
        self.assertIn("cannot find symbol", ai.seen[-1]["prompt"])
        self.assertEqual(gh.files(full)["www/index.html"], b"<html>fixed</html>")

    def test_unknown_failure_asks_the_ai_to_explain(self):
        hub, tg, gh, ai = make()
        connect(hub)
        run(hub.apk.create(1, "X App", "url", url="https://x.example.com"))
        ai.answers["explain"].append("משהו בהגדרות לא תקין. נסה שוב.")
        gh.finish("octo/apk-x-app", success=False, failed_step="Capacitor project", log="weird thing happened")
        run(hub.apk.tick())
        self.assertIn("משהו בהגדרות לא תקין", hub.db.one("SELECT error FROM apk_builds")["error"])
        self.assertIn("npm ו-Capacitor", hub.db.one("SELECT error FROM apk_builds")["error"])

    def test_zip_upgrade_replaces_code_and_native_projects_switch_java(self):
        hub, tg, gh, ai = make()
        connect(hub)
        mode, files = detect(read_zip(zip_of({"index.html": "<html>1</html>", "old.js": "x"})))
        b = run(hub.apk.create(1, "Site", "web", files=files))
        full = "octo/apk-site"
        self.assertIn("www/old.js", gh.files(full))
        gh.finish(full)
        run(hub.apk.tick())
        run(hub.apk.upgrade(1, b["app_id"], "zip", zip_bytes=zip_of({"new/index.html": "<html>2</html>"})))
        f = gh.files(full)
        self.assertEqual(f["www/index.html"], b"<html>2</html>")
        self.assertNotIn("www/old.js", f)
        self.assertIn("icons/icon.png", f)                     # the icon stays
        gh.finish(full)
        run(hub.apk.tick())
        # a native project
        mode, nfiles = detect(read_zip(zip_of({"settings.gradle": "include ':app'", "app/build.gradle": "x"})))
        nb = run(hub.apk.create(1, "Native", "native", files=nfiles))
        nf = gh.files("octo/apk-native")
        self.assertNotIn("package.json", nf)
        self.assertNotIn("icons/icon.png", nf)
        self.assertEqual(json.loads(nf["app.json"])["java"], "17")
        gh.finish("octo/apk-native")
        run(hub.apk.tick())
        run(hub.apk.upgrade(1, nb["app_id"], "java"))
        self.assertEqual(json.loads(gh.files("octo/apk-native")["app.json"])["java"], "21")

    def test_name_taken_gets_a_number_and_import_brings_apps_back(self):
        hub, tg, gh, ai = make()
        connect(hub)
        run(hub.apk.create(1, "Dup", "url", url="https://a.example.com"))
        run(hub.apk.create(1, "Dup", "url", url="https://b.example.com"))
        self.assertIn("octo/apk-dup-2", gh.repos)
        gh.finish("octo/apk-dup")
        run(hub.apk.tick())
        hub.db.x("DELETE FROM apk_apps")
        added = run(hub.apk.import_repos(1))
        self.assertEqual(sorted(added), ["Dup", "Dup"])
        row = hub.db.one("SELECT * FROM apk_apps WHERE repo='octo/apk-dup'")
        self.assertEqual((row["version"], row["package"]), ("1.0.0", "com.octo.dup"))
        with self.assertRaises(ApkError):                      # the key of an imported app is only in GitHub
            hub.apk.signing_backup(1, row["id"])

    def test_big_apk_is_sent_as_a_link_and_signing_backup(self):
        hub, tg, gh, ai = make()
        connect(hub)
        b = run(hub.apk.create(1, "Big", "url", url="https://big.example.com"))
        gh.finish("octo/apk-big", apk_size=60 * 2**20)
        run(hub.apk.tick())
        self.assertEqual(tg.docs, [])
        self.assertIn("גדול מ-50MB", tg.sent[-1][1])
        name, data, cap = hub.apk.signing_backup(1, b["app_id"])
        self.assertEqual(name, "apk-big-signing.p12")
        self.assertIn("סיסמה", cap)
        self.assertTrue(data)

    def test_access_is_for_admins_unless_opened_and_apps_are_private_per_user(self):
        hub, tg, gh, ai = make()
        self.assertTrue(hub.apk.can_use(1))
        self.assertFalse(hub.apk.can_use(2))
        hub.s.apk_access = "users"
        self.assertTrue(hub.apk.can_use(2))
        self.assertFalse(hub.apk.can_use(99))                  # not an allowed user of the bot at all
        connect(hub)
        b = run(hub.apk.create(1, "Mine", "url", url="https://m.example.com"))
        with self.assertRaises(ApkError):
            hub.apk.app(2, b["app_id"])

    def test_log_helpers(self):
        log = "\n".join(["2026-12-14T10:00:00.1Z line %d" % i for i in range(200)] +
                        ["2026-12-14T10:00:01.0Z > Could not resolve com.foo:bar:1.0"])
        ex = excerpt(log)
        self.assertNotIn("2026-12-14T", ex)
        self.assertIn("תקלת רשת", hint(ex) or hint("Could not resolve x"))

    def test_dispatch_waits_for_a_new_workflow(self):
        hub, tg, gh, ai = make()
        connect(hub)
        gh.fail_dispatch = 2
        from app.apk import github as G
        orig = G.asyncio.sleep

        async def fast(_s):
            await orig(0)
        G.asyncio.sleep = fast
        try:
            b = run(hub.apk.create(1, "Slow", "url", url="https://s.example.com"))
        finally:
            G.asyncio.sleep = orig
        self.assertEqual(b["status"], "queued")


# =============================================================================== in the chat
def msg(uid, text="", mid=10, **extra):
    m = {"message_id": mid, "chat": {"id": uid, "type": "private"}, "from": {"id": uid}, **extra}
    if text:
        m["text"] = text
    return {"update_id": 1, "message": m}


def shown(tg) -> list[str]:
    """Every text the user saw: new messages and edits (a live card edits the message that said "preparing")."""
    return [x[1] for x in tg.sent] + [p.get("text", "") for m, p in tg.calls if m == "editMessageText"]


def cb(uid, data):
    return {"update_id": 1, "callback_query": {"id": "q", "from": {"id": uid}, "data": data,
                                               "message": {"message_id": 3, "chat": {"id": uid}}}}


class ChatTests(unittest.TestCase):
    def drive(self, bot, *updates):
        async def go():
            for u in updates:
                await bot.handle(u)
                if bot.apk_ui._tasks:
                    await asyncio.gather(*list(bot.apk_ui._tasks))
        run(go())

    def test_github_command_deletes_the_token_message_and_wizard_builds_from_a_site(self):
        hub, tg, gh, ai = make()
        bot = Bot(hub)
        self.drive(bot, msg(1, "/apk"))
        self.assertIn("לחבר את GitHub", tg.sent[-1][1])
        self.drive(bot, msg(1, f"/github {TOKEN}", mid=55))
        self.assertIn(("deleteMessage", {"chat_id": 1, "message_id": 55}), tg.calls)
        self.assertIn("@octo", tg.sent[-1][1])
        self.drive(bot, cb(1, "ak:new"), cb(1, "ak:src:url"), msg(1, "המספרה"), msg(1, "barber.example.com"),
                   cb(1, "ak:icon:auto"))
        self.assertIn("apk-hmsprh", tg.sent[-1][1])
        self.assertIn("פרטי", tg.sent[-1][1])
        self.drive(bot, cb(1, "ak:priv"), cb(1, "ak:slug"), msg(1, "Barber Shop"))
        self.assertIn("apk-barber-shop (ציבורי)", tg.sent[-1][1])
        self.drive(bot, cb(1, "ak:go"))
        self.assertIn("octo/apk-barber-shop", gh.repos)
        self.assertFalse(gh.repos["octo/apk-barber-shop"]["private"])
        self.assertTrue(any("בונה את המספרה v1.0.0" in t for t in shown(tg)))
        # free text goes back to the AI chat once the wizard is done
        self.assertEqual(bot.apk_ui.flows, {})

    def test_zip_and_picture_in_the_wizard_and_upgrade_by_name(self):
        hub, tg, gh, ai = make()
        bot = Bot(hub)
        connect(hub)
        tg.downloads["z1"] = zip_of({"site/index.html": "<html>hi</html>"})
        photo = io.BytesIO()
        Image.new("RGB", (64, 64), (10, 120, 200)).save(photo, "PNG")
        tg.downloads["p1"] = photo.getvalue()
        self.drive(bot, cb(1, "ak:new"), cb(1, "ak:src:zip"), msg(1, "Portfolio"),
                   msg(1, document={"file_id": "z1", "file_name": "site.zip", "mime_type": "application/zip",
                                    "file_size": 300}))
        self.assertIn("קיבלתי אתר (1 קבצים)", "\n".join(t for _c, t, _k in tg.sent))
        self.drive(bot, msg(1, photo=[{"file_id": "p1", "file_size": 100}]), cb(1, "ak:go"))
        files = gh.files("octo/apk-portfolio")
        self.assertEqual(files["www/index.html"], b"<html>hi</html>")
        self.assertEqual(json.loads(files["app.json"])["color"], "#0A78C8")
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM files")["c"], 0)     # the zip was not indexed as a file
        gh.finish("octo/apk-portfolio")
        run(hub.apk.tick())
        ai.answers["edit"].append("=== FILE: www/index.html ===\n<html>v2</html>\n=== END FILE ===\n=== NOTE ===\nכותרת\n")
        self.drive(bot, msg(1, "שדרג את Portfolio: תוסיף כותרת גדולה"))
        self.assertEqual(gh.files("octo/apk-portfolio")["www/index.html"], b"<html>v2</html>")
        self.assertTrue(any("v1.0.1" in t for t in shown(tg)))
        # a sentence that only looks like a command, with no such app, still goes to the AI
        self.assertFalse(run(bot.apk_ui.maybe_upgrade_by_name(1, 1, "שדרג את המחשב: יותר זיכרון")))

    def test_regular_user_without_access_and_keyboard_button(self):
        hub, tg, gh, ai = make()
        bot = Bot(hub)
        self.drive(bot, msg(2, "/apk"))
        self.assertIn("למנהלים בלבד", tg.sent[-1][1])
        kb_user = bot.main_keyboard(False, hub.apk.can_use(2))
        kb_admin = bot.main_keyboard(True, hub.apk.can_use(1))
        flat = lambda kb: [b["text"] for row in kb["keyboard"] for b in row]  # noqa: E731
        self.assertNotIn("📱 בניית APK", flat(kb_user))
        self.assertEqual(flat(kb_admin), ["⚙️ ניהול", "📋 המשימות שלי", "⋯ עוד"])   # 2.50.0: APK is in ⋯ עוד
        hub.s.apk_access = "users"
        self.drive(bot, msg(2, "/apk"))
        self.assertIn("לחבר את GitHub", tg.sent[-1][1])

    def test_app_screen_buttons_and_failed_build_actions(self):
        hub, tg, gh, ai = make()
        bot = Bot(hub)
        connect(hub)
        b = run(hub.apk.create(1, "Shop", "url", url="https://s.example.com"))
        gh.finish("octo/apk-shop", success=False, log="Could not resolve com.x:y:1")
        run(hub.apk.tick())
        self.drive(bot, cb(1, f"ak:app:{b['app_id']}"))
        text, kw = tg.sent[-1][1], tg.sent[-1][2]
        self.assertIn("הבנייה האחרונה נכשלה", text)
        datas = [x.get("callback_data") for row in kw["reply_markup"]["inline_keyboard"] for x in row]
        for want in ("ak:upai:", "ak:upzip:", "ak:upurl:", "ak:upicon:", "ak:rebuild:", "ak:key:"):
            self.assertTrue(any(d and d.startswith(want) for d in datas), want)
        self.drive(bot, cb(1, f"ak:retry:{b['id']}"))
        self.assertIn("בונה את", tg.sent[-1][1])                                  # the build's live card
        self.drive(bot, cb(1, f"ak:cancelb:{hub.apk.active_build(b['app_id'])['id']}"))
        self.assertIn("בוטלה", shown(tg)[-1])
        self.drive(bot, cb(1, f"ak:log:{b['id']}"))
        self.assertIn("Could not resolve", tg.sent[-1][1])


class RouterTimeoutTests(unittest.TestCase):
    def test_long_ai_calls_get_a_longer_timeout(self):
        db = DB(":memory:")
        seen = []

        class C(FakeClient):
            async def post(self, url, headers=None, json=None, timeout=None, **kw):
                seen.append(timeout)
                return await super().post(url, headers=headers, json=json)
        from tests.test_core import ok_openai
        r = AIRouter(db, "k", C([("groq", [ok_openai("x")])]), 7)
        r.add_from_preset("groq", "gsk_" + "k" * 20)
        run(r.chat([{"role": "user", "content": "hi"}]))
        run(r.chat([{"role": "user", "content": "hi"}], timeout=300))
        self.assertEqual(seen, [7, 300])


if __name__ == "__main__":
    unittest.main()
