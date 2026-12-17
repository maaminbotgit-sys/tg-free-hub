"""Wave 10 (2.28.0): the bot's own Android apps: native switches in the build, push, crash reports, versions, links."""
import asyncio
import base64
import io
import json
import os
import runpy
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.apk import keystore, native, template  # noqa: E402
from app.apk_x import NATIVE  # noqa: E402
from app.security import encrypt  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave10_keys.txt"), encoding="utf-8").read().split()
W3 = ["shortcuts_home_screen", "share_target", "splash_branding"]                 # wave 3, built with the APK pipeline
BASE = "https://bot.example.com"
MANIFEST_REL = "AndroidManifest.xml"


def run(c):
    return asyncio.run(c)


def sa_json():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return json.dumps({"type": "service_account", "project_id": "demo-proj", "private_key": pem, "client_email": "bot@demo-proj.iam.gserviceaccount.com",
                       "token_uri": "https://oauth2.googleapis.com/token"}), key


GS = json.dumps({"project_info": {"project_id": "demo-proj"}, "client": [{"client_info": {"android_client_info": {"package_name": "com.x.app"}}}]})


class Wave10(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub(public_url=BASE)
        self.x = self.hub.apkx
        self.reg = self.hub.core.reg
        self.reg.set_many(KEYS + W3, "on", 1, with_deps=True)
        now = time.time()
        self.ks = keystore.make("Movies")
        self.app_id = self.hub.db.x(
            "INSERT INTO apk_apps(user_id,name,slug,repo,package,mode,url,keystore_enc,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (1, "סרטים", "movies", "me/apk-movies", "com.me.movies", "url", BASE + "/movies.html?app=1",
             encrypt(self.hub.s.secret_key, json.dumps(self.ks)), now, now))
        self.hub.db.x("INSERT INTO apk_apps(user_id,name,slug,repo,package,mode,url,created,updated) VALUES(?,?,?,?,?,?,?,?,?)",
                      (1, "אתר אחר", "other", "me/apk-other", "com.me.other", "url", "https://other.example.org/", now, now))

    def row(self, app_id=None):
        return self.hub.db.one("SELECT * FROM apk_apps WHERE id=?", (app_id or self.app_id,))

    def test_keys(self):
        self.assertEqual(len(KEYS), 30)
        for k in KEYS + W3:
            self.assertIn(k, features.LIVE, k)
        self.assertTrue(NATIVE <= set(KEYS + W3) | {"apk_native_player"})          # (2.35.0: the full player)

    # ------------------------------------------------------------ what goes into the build
    def test_native_config_only_for_bot_apps(self):
        self.x._set_secret("google_services", GS)
        self.hub.features.set_cfg("apk_server_fallback", urls="https://b1.example.net, http://bad.example, https://b2.example.net/")
        c = self.x.native_config(self.row())
        self.assertEqual(c["public_host"], "bot.example.com")
        self.assertIn("apk_bg_audio", c["native"])
        self.assertEqual(c["fallbacks"], ["https://b1.example.net", "https://b2.example.net"])
        self.assertEqual(json.loads(base64.b64decode(c["google_services_b64"]))["project_info"]["project_id"], "demo-proj")
        other = self.hub.db.one("SELECT * FROM apk_apps WHERE slug='other'")
        self.assertEqual(self.x.native_config(other), {})
        self.assertEqual([a["kind"] for a in self.x.bot_apps()], ["movies"])

    def test_template_with_native(self):
        d = dict(self.row())
        d["asset"] = "movies-1.0.0.apk"
        d.update(self.x.native_config(self.row()))
        d["fallbacks"] = ["https://b1.example.net"]
        files = template.managed_files(d, "1.0.0", 3, "x")
        pkg = json.loads(files["package.json"])["dependencies"]
        for dep in native.plugins(d["native"]):
            self.assertIn(dep, pkg)
        self.assertIn("tools/apply_native.py", files)
        cap = json.loads(files["capacitor.config.json"])
        self.assertEqual(cap["backgroundColor"], "#0D0F14")
        self.assertIn("b1.example.net", cap["server"]["allowNavigation"])
        self.assertIn("plugins", cap)
        aj = json.loads(files["app.json"])
        self.assertEqual(sorted(aj["native"]), sorted(d["native"]))
        off = files["www/offline.html"].decode()
        self.assertIn("b1.example.net", off)
        self.assertIn("setTimeout", off)
        compile(files["tools/apply_native.py"].decode(), "apply_native.py", "exec")
        # switches off: a plain app, exactly as before wave 10
        self.reg.set_many(KEYS + W3 + ["apk_native_player"], "off", 1)       # (+ 2.35.0's full player)
        d2 = dict(self.row())
        d2["asset"] = "a.apk"
        d2.update(self.x.native_config(self.row()))
        f2 = template.managed_files(d2, "1.0.0", 3, "x")
        self.assertNotIn("tools/apply_native.py", f2)
        self.assertNotIn("plugins", json.loads(f2["capacitor.config.json"]))

    def test_apply_native_on_fake_android_tree(self):
        from PIL import Image
        tmp = tempfile.mkdtemp()
        try:
            main = os.path.join(tmp, "android", "app", "src", "main")
            os.makedirs(os.path.join(main, "res", "mipmap-hdpi"))
            os.makedirs(os.path.join(main, "res", "mipmap-anydpi-v26"))
            open(os.path.join(main, "AndroidManifest.xml"), "w").write(
                '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n<application>\n'
                '        <activity android:name=".MainActivity" android:exported="true" android:launchMode="singleTask">\n'
                '            <intent-filter>\n                <action android:name="android.intent.action.MAIN" />\n'
                '                <category android:name="android.intent.category.LAUNCHER" />\n            </intent-filter>\n'
                '        </activity>\n</application>\n</manifest>\n')
            open(os.path.join(tmp, "android", "app", "build.gradle"), "w").write(
                "android {\n  buildTypes {\n    release {\n            minifyEnabled false\n"
                "            proguardFiles getDefaultProguardFile('proguard-android.txt'), 'proguard-rules.pro'\n    }\n  }\n}\n")
            img = Image.new("RGBA", (108, 108), (0, 0, 0, 0))
            img.paste((255, 0, 0, 255), (30, 30, 78, 78))
            buf = io.BytesIO()
            img.save(buf, "PNG")
            open(os.path.join(main, "res", "mipmap-hdpi", "ic_launcher_foreground.png"), "wb").write(buf.getvalue())
            open(os.path.join(main, "res", "mipmap-anydpi-v26", "ic_launcher.xml"), "w").write(
                '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n</adaptive-icon>\n')
            app = {"name": "סרטים", "package": "com.me.movies", "native": sorted(NATIVE), "public_host": "bot.example.com",
                   "google_services_b64": base64.b64encode(GS.encode()).decode()}
            open(os.path.join(tmp, "app.json"), "w").write(json.dumps(app))
            os.makedirs(os.path.join(tmp, "tools"))
            script = os.path.join(tmp, "tools", "apply_native.py")
            open(script, "w").write(native.APPLY_NATIVE)
            runpy.run_path(script, run_name="__main__")
            runpy.run_path(script, run_name="__main__")                        # twice: it changes nothing the second time
            m = open(os.path.join(main, "AndroidManifest.xml")).read()
            self.assertEqual(m.count("HubAudioService"), 1)
            self.assertEqual(m.count("android.permission.POST_NOTIFICATIONS"), 1)
            self.assertIn("FOREGROUND_SERVICE_MEDIA_PLAYBACK", m)
            self.assertIn("supportsPictureInPicture", m)
            self.assertEqual(m.count("android.intent.action.SEND"), 1)                         # share_target
            self.assertEqual(m.count("android.app.shortcuts"), 1)                              # shortcuts_home_screen
            self.assertEqual(m.count('android:autoVerify="true"'), 1)                          # apk_deep_links
            act = m[m.index('android:name=".MainActivity"'):m.index("</activity>")]
            for part in ("action.SEND", "android.app.shortcuts", "autoVerify"):
                self.assertIn(part, act)                                                    # all inside MainActivity
            sc = open(os.path.join(main, "res", "xml", "hub_shortcuts.xml"), encoding="utf-8").read()
            self.assertIn('android:data="https://bot.example.com/music.html?app=1"', sc)
            self.assertIn('android:targetClass="com.me.movies.MainActivity"', sc)
            self.assertIn("hub_sc_movies", open(os.path.join(main, "res", "values", "hub_shortcuts.xml"), encoding="utf-8").read())
            import xml.dom.minidom
            for f in (MANIFEST_REL, "res/xml/hub_shortcuts.xml", "res/values/hub_shortcuts.xml", "res/xml/locales_config.xml"):
                xml.dom.minidom.parse(os.path.join(main, f))                                    # well formed
            java = os.path.join(main, "java", "com", "me", "movies")
            for f in ("HubNativePlugin.java", "HubAudioService.java", "MainActivity.java"):
                t = open(os.path.join(java, f)).read()
                self.assertIn("package com.me.movies;", t)
                self.assertNotIn("__PKG__", t)
            self.assertIn("takeShare", open(os.path.join(java, "HubNativePlugin.java")).read())
            g = open(os.path.join(tmp, "android", "app", "build.gradle")).read()
            self.assertIn("minifyEnabled true", g)
            self.assertEqual(g.count("shrinkResources true"), 1)
            self.assertEqual(open(os.path.join(tmp, "android", "app", "proguard-rules.pro")).read().count("apk_shrink"), 1)
            self.assertEqual(json.load(open(os.path.join(tmp, "android", "app", "google-services.json")))["project_info"]["project_id"], "demo-proj")
            self.assertTrue(os.path.exists(os.path.join(main, "res", "mipmap-hdpi", "ic_launcher_monochrome.png")))
            self.assertEqual(open(os.path.join(main, "res", "mipmap-anydpi-v26", "ic_launcher.xml")).read().count("<monochrome"), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ------------------------------------------------------------ versions
    def test_versions_and_min_build(self):
        now = time.time()
        for code, url in ((4, "https://gh/x/4.apk"), (5, "https://gh/x/5.apk")):
            self.hub.db.x("INSERT INTO apk_builds(app_id,version,code,kind,request_id,status,apk_url,size,created) VALUES(?,?,?,?,?,?,?,?,?)",
                          (self.app_id, f"1.0.{code}", code, "url", f"r{code}", "ok", url, 1000, now))
        self.assertEqual(self.x.versions()["movies"]["build"], 5)
        self.hub.features.set_cfg("apk_force_update", min_builds='{"movies": 5, "all": 2}')
        info = self.x.app_info()
        self.assertEqual(info["apps"]["movies"]["url"], "https://gh/x/5.apk")
        self.assertEqual(info["min_builds"], {"movies": 5, "music": 2, "admin": 2})
        self.hub.features.set_cfg("apk_force_update", min_builds="not json")
        self.assertEqual(self.x.min_build("movies"), 0)

    # ------------------------------------------------------------ crash reports
    def test_client_log_dedupe(self):
        a = self.x.client_log(0, "TypeError: x is null", "at f (music.html:10)", "music.html?x=1", "1.0.3", "Pixel")
        b = self.x.client_log(0, "TypeError: x is null", "at f (music.html:10)", "music.html?y=2", "1.0.4", "Pixel")
        self.assertEqual(a, b)
        c = self.x.client_log(0, "other", "", "music.html")
        self.assertNotEqual(a, c)
        errs = self.x.client_errors()
        self.assertEqual(len(errs), 2)
        self.assertEqual([e["count"] for e in errs if e["id"] == a], [2])
        self.x.clear_errors()
        self.assertEqual(self.x.client_errors(), [])
        self.reg.set_state("apk_crash_report", "off", 1, force=True)
        self.assertIsNone(self.x.client_log(0, "x"))

    # ------------------------------------------------------------ push
    def test_push_tokens_and_send(self):
        raw, key = sa_json()
        with self.assertRaises(ValueError):
            self.x.set_service_account('{"type": "other"}')
        with self.assertRaises(ValueError):
            self.x.set_google_services('{"a": 1}')
        st = self.x.set_service_account(raw)
        self.assertEqual(st["project"], "demo-proj")
        self.assertNotIn("private_key", json.dumps(st))
        self.assertNotIn("PRIVATE", self.hub.db.meta_get("apkx:service_account", ""))     # stored encrypted
        with self.assertRaises(ValueError):
            self.x.save_token(5, "short")
        self.x.save_token(5, "t" * 40, "movies")
        self.x.save_token(6, "u" * 40, "music")
        self.assertEqual(len(self.x.tokens("movies")), 1)
        self.assertEqual(len(self.x.tokens("user:6")), 1)
        calls = []

        async def post(url, data, json_body, headers):
            calls.append((url, data, json_body, headers))
            if "oauth2" in url:
                head, body, sig = data["assertion"].split(".")
                from cryptography.hazmat.primitives import hashes
                from cryptography.hazmat.primitives.asymmetric import padding
                pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
                key.public_key().verify(pad(sig), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
                self.assertEqual(json.loads(pad(body))["iss"], "bot@demo-proj.iam.gserviceaccount.com")
                return 200, {"access_token": "AT", "expires_in": 3600}
            if json_body["message"]["token"].startswith("u"):
                return 404, {"error": {"status": "NOT_FOUND"}}
            return 200, {"name": "m1"}
        self.x.post_fn = post
        r = run(self.x.push("שלום", "סרט חדש", "all", "https://bot.example.com/movies.html"))
        self.assertEqual(r, {"sent": 1, "failed": 1})
        self.assertEqual(len(self.x.tokens()), 1)                               # the dead token is gone
        self.assertIn("demo-proj", calls[1][0])
        self.assertEqual(calls[1][3]["Authorization"], "Bearer AT")
        run(self.x.push("a", "b"))
        self.assertEqual(sum(1 for c in calls if "oauth2" in c[0]), 1)          # the access token is reused
        self.reg.set_state("apk_push_fcm", "off", 1, force=True)
        with self.assertRaises(RuntimeError):
            run(self.x.push("a", "b"))

    # ------------------------------------------------------------ deep links
    def test_assetlinks(self):
        out = self.x.assetlinks()
        self.assertEqual(len(out), 1)
        t = out[0]["target"]
        self.assertEqual(t["package_name"], "com.me.movies")
        self.assertEqual(len(t["sha256_cert_fingerprints"][0].split(":")), 32)

    def test_native_changed(self):
        self.assertTrue(self.x.native_changed())
        self.x.mark_built()
        self.assertFalse(self.x.native_changed())
        self.reg.set_state("apk_pip_video", "off", 1, force=True)
        self.assertTrue(self.x.native_changed())
        self.reg.set_state("apk_smart_back", "off", 1, force=True)              # not native: no rebuild needed for it
        self.x.mark_built()
        self.assertFalse(self.x.native_changed())

    # ------------------------------------------------------------ pages
    def test_pages_load_the_client(self):
        web = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
        for p in ("index.html", "me.html", "movies.html", "music.html", "my.html"):
            t = open(os.path.join(web, p), encoding="utf-8").read()
            self.assertIn("core/apk-x.js", t, p)
        js = open(os.path.join(web, "core", "apk-x.js"), encoding="utf-8").read()
        for k in KEYS:
            if k not in ("apk_shrink", "apk_adaptive_icon", "apk_per_app_locale", "apk_server_fallback", "apk_offline_autoretry"):
                self.assertTrue(k in js, k)                                     # the others live in the build (native.py)

    # ------------------------------------------------------------ http
    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        adm, usr = {"id": 1, "is_admin": True}, {"id": 5, "is_admin": False}
        st, r = call(app, "GET", "/api/admin/apkx", user=adm)
        self.assertEqual(st, 200)
        self.assertTrue(r["on"]["apk_bg_audio"])
        self.assertEqual([a["kind"] for a in r["bot_apps"]], ["movies"])
        self.assertIn("errors", r)
        self.assertEqual(call(app, "POST", "/api/client-log", body={"msg": "boom", "page": "movies.html"}, headers={"x-forwarded-for": "9.9.9.9"})[0], 200)
        self.assertEqual(self.x.client_errors()[0]["msg"], "boom")
        self.assertEqual(call(app, "POST", "/api/app/push-token", user=usr, body={"token": "z" * 30, "app": "movies"})[0], 200)
        self.assertEqual(call(app, "POST", "/api/app/push-token", user=usr, body={"token": "z"})[0], 400)
        self.assertEqual(call(app, "PUT", "/api/admin/apkx/push-config", user=adm, body={"google_services": "{bad"})[0], 400)
        self.assertTrue(call(app, "PUT", "/api/admin/apkx/push-config", user=adm, body={"google_services": GS})[1]["google_services"])
        self.assertEqual(call(app, "POST", "/api/admin/push", user=adm, body={"title": "a", "text": "b"})[0], 400)     # no service account
        st, links = call(app, "GET", "/.well-known/assetlinks.json")
        self.assertEqual(st, 200)
        self.assertEqual(call(app, "GET", "/api/app/apps")[0], 200)
        self.reg.set_many(KEYS, "off", 1)
        self.assertEqual(call(app, "POST", "/api/client-log", body={"msg": "x"})[0], 404)
        self.assertEqual(call(app, "GET", "/api/app/apps")[0], 404)
        self.assertEqual(call(app, "POST", "/api/app/push-token", user=usr, body={"token": "z" * 30})[0], 404)


if __name__ == "__main__":
    unittest.main()
