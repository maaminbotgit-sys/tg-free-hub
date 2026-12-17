"""Wave 10: the bot's own Android apps (the Capacitor wrapper). Each idea is a switch, off by default.

Server side (this file): the version check and the forced update, crash reports from the apps, push tokens and FCM
sending, the deep-link verification file, and what the APK factory needs to build the native parts (which plugins,
which Android patches, backup addresses, google-services.json). The page side is web/core/apk-x.js; the Android
side is written into the app repo by app/apk/native.py and applied on GitHub's build machine.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from urllib.parse import urlparse

from . import features

log = logging.getLogger("apkx")
on = features.on

SCHEMA = """
CREATE TABLE IF NOT EXISTS client_errors(id INTEGER PRIMARY KEY AUTOINCREMENT, sig TEXT NOT NULL, msg TEXT NOT NULL, stack TEXT NOT NULL DEFAULT '',
  page TEXT NOT NULL DEFAULT '', app_version TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', count INTEGER NOT NULL DEFAULT 1,
  first REAL NOT NULL, last REAL NOT NULL, users INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS idx_client_errors_sig ON client_errors(sig);
CREATE TABLE IF NOT EXISTS device_tokens(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, app TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT 'android',
  created REAL NOT NULL, last REAL NOT NULL, fails INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_device_tokens_user ON device_tokens(user_id);
"""

KEYS_10 = ("apk_smart_back", "apk_double_back_exit", "apk_deep_links", "apk_push_fcm", "apk_local_notifs", "apk_bg_audio",
           "apk_media_session", "apk_pip_video", "apk_cast", "apk_service_worker", "apk_offline_songs", "apk_native_splash",
           "apk_statusbar_theme", "apk_keep_awake", "apk_rotate_fullscreen", "apk_immersive", "apk_adaptive_icon", "apk_update_check",
           "apk_force_update", "apk_biometric", "apk_native_share", "apk_clipboard_hint", "apk_network_aware", "apk_data_saver",
           "apk_crash_report", "apk_shrink", "apk_server_fallback", "apk_offline_autoretry", "apk_per_app_locale", "apk_edge_polish")
# switches that change the Android project itself (they need a new build of the app)
NATIVE = {"apk_deep_links", "apk_push_fcm", "apk_local_notifs", "apk_bg_audio", "apk_pip_video", "apk_native_splash",
          "apk_statusbar_theme", "apk_keep_awake", "apk_immersive", "apk_adaptive_icon", "apk_biometric", "apk_native_share",
          "apk_clipboard_hint", "apk_network_aware", "apk_shrink", "apk_server_fallback", "apk_offline_autoretry", "apk_per_app_locale",
          "shortcuts_home_screen", "share_target", "splash_branding", "apk_native_player"}
BOT_PAGES = {"movies": "/movies.html", "music": "/music.html", "admin": "/index.html"}
MAX_ERRORS = 500
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


class ApkX:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._fcm_token: tuple[str, float] = ("", 0.0)
        self.post_fn = None                       # tests replace the HTTP sender

    # ================================================================ which app is it, and the factory's view of it
    def kind_of(self, url: str) -> str | None:
        """movies / music / admin when this APK row wraps one of the bot's own pages."""
        base = (self.hub.s.public_url or "").rstrip("/")
        if not base or not url or urlparse(url).hostname != urlparse(base).hostname:
            return None
        path = urlparse(url).path or "/"
        for kind, page in BOT_PAGES.items():
            if path.endswith(page):
                return kind
        return None

    def native_config(self, row) -> dict:
        """What app/apk/template.py writes into a bot app: the native switches that are on, and their settings."""
        url = row["url"] if "url" in row.keys() else ""
        if not self.kind_of(url):
            return {}
        nat = sorted(k for k in NATIVE if on(k))
        out: dict = {"native": nat}
        base = (self.hub.s.public_url or "").rstrip("/")
        out["public_host"] = urlparse(base).hostname or ""
        if "apk_server_fallback" in nat:
            out["fallbacks"] = self.fallbacks()
        if "apk_push_fcm" in nat:
            gs = self.google_services()
            if gs:
                out["google_services_b64"] = base64.b64encode(gs.encode()).decode()
            else:                                    # no Firebase file: the push plugin would close the app on start
                out["native"] = [k for k in nat if k != "apk_push_fcm"]
        return out

    def fallbacks(self) -> list[str]:
        raw = str(features.cfg("apk_server_fallback", "urls", "") or "")
        return [u.strip().rstrip("/") for u in raw.replace("\n", ",").split(",") if u.strip().startswith("https://")][:5]

    # ================================================================ apk_update_check + apk_force_update
    def versions(self) -> dict:
        """The newest good build of each of the bot's apps: {kind: {version, build, url, size}}."""
        out = {}
        try:
            rows = self.db.q("SELECT a.id, a.url, b.version, b.code, b.apk_url, b.size FROM apk_apps a JOIN apk_builds b ON b.app_id=a.id "
                             "WHERE b.status='ok' AND b.apk_url!='' ORDER BY b.id DESC")
        except Exception:  # noqa: BLE001 - no factory tables
            rows = []
        for r in rows:
            k = self.kind_of(r["url"])
            if k and k not in out:
                out[k] = {"version": r["version"], "build": r["code"], "url": r["apk_url"], "size": r["size"] or 0}
        return out

    def min_build(self, kind: str) -> int:
        if not on("apk_force_update"):
            return 0
        try:
            d = json.loads(str(features.cfg("apk_force_update", "min_builds", "{}") or "{}"))
        except ValueError:
            d = {}
        return int(d.get(kind, d.get("all", 0)) or 0)

    def app_info(self) -> dict:
        out = {}
        if on("apk_update_check"):
            out["apps"] = self.versions()
        if on("apk_force_update"):
            out["min_builds"] = {k: self.min_build(k) for k in BOT_PAGES}
        return out

    # ================================================================ apk_crash_report
    def client_log(self, uid: int, msg: str, stack: str = "", page: str = "", version: str = "", model: str = "") -> int | None:
        if not on("apk_crash_report"):
            return None
        sec = getattr(self.hub, "sec", None)
        clean = (lambda s: sec.clean_text(s)) if sec is not None and hasattr(sec, "clean_text") else (lambda s: s)
        msg, stack = clean(str(msg))[:400], clean(str(stack))[:2000]
        page, version, model = str(page)[:80], str(version)[:20], str(model)[:60]
        first_line = (stack.splitlines() or [""])[0][:120]
        sig = hashlib.sha1(f"{msg}|{first_line}|{page.split('?')[0]}".encode()).hexdigest()[:20]
        now = time.time()
        r = self.db.one("SELECT id FROM client_errors WHERE sig=?", (sig,))
        if r:
            self.db.x("UPDATE client_errors SET count=count+1, last=?, app_version=?, model=? WHERE id=?", (now, version, model, r["id"]), mark_dirty=False)
            return r["id"]
        eid = self.db.x("INSERT INTO client_errors(sig,msg,stack,page,app_version,model,first,last) VALUES(?,?,?,?,?,?,?,?)",
                        (sig, msg, stack, page, version, model, now, now), mark_dirty=False)
        self.db.x("DELETE FROM client_errors WHERE id NOT IN (SELECT id FROM client_errors ORDER BY last DESC LIMIT ?)", (MAX_ERRORS,), mark_dirty=False)
        if self.db.one("SELECT COUNT(*) c FROM client_errors WHERE first>?", (now - 3600,))["c"] == 5:
            self.hub._spawn(self.hub.notify_admins("📱 5 שגיאות חדשות מהאפליקציות בשעה האחרונה. פירוט: 🛰 מתקדם ← 🐞 שגיאות מהאפליקציות."))
        return eid

    def client_errors(self, limit: int = 100) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM client_errors ORDER BY last DESC LIMIT ?", (int(limit),))]

    def clear_errors(self) -> None:
        self.db.x("DELETE FROM client_errors")

    # ================================================================ apk_push_fcm
    def save_token(self, uid: int, token: str, app: str = "", platform: str = "android") -> None:
        token = token.strip()
        if not (20 <= len(token) <= 400):
            raise ValueError("טוקן לא תקין")
        now = time.time()
        self.db.x("INSERT INTO device_tokens(token,user_id,app,platform,created,last) VALUES(?,?,?,?,?,?) "
                  "ON CONFLICT(token) DO UPDATE SET user_id=excluded.user_id, app=excluded.app, last=excluded.last, fails=0",
                  (token, int(uid), app[:20], platform[:20], now, now))

    def drop_token(self, token: str) -> None:
        self.db.x("DELETE FROM device_tokens WHERE token=?", (token,))

    def tokens(self, target: str = "all") -> list[dict]:
        if target.startswith("user:"):
            return [dict(r) for r in self.db.q("SELECT * FROM device_tokens WHERE user_id=?", (int(target[5:]),))]
        if target in BOT_PAGES:
            return [dict(r) for r in self.db.q("SELECT * FROM device_tokens WHERE app=?", (target,))]
        if target == "admins":
            ids = sorted(self.hub.s.admin_ids) or [0]
            return [dict(r) for r in self.db.q(f"SELECT * FROM device_tokens WHERE user_id IN ({','.join('?' * len(ids))})", tuple(ids))]
        return [dict(r) for r in self.db.q("SELECT * FROM device_tokens")]

    def _secret(self, name: str) -> str:
        enc = self.db.meta_get(f"apkx:{name}", "")
        if not enc:
            return ""
        try:
            from .security import decrypt
            return decrypt(self.hub.s.secret_key, enc)
        except Exception:  # noqa: BLE001
            return ""

    def _set_secret(self, name: str, value: str) -> None:
        from .security import encrypt
        self.db.meta_set(f"apkx:{name}", encrypt(self.hub.s.secret_key, value) if value else "")

    def google_services(self) -> str:
        return self._secret("google_services")

    def set_google_services(self, text: str) -> dict:
        """google-services.json of the Firebase project (it goes into the app when it is built)."""
        if text.strip():
            try:
                d = json.loads(text)
            except ValueError:
                raise ValueError("קובץ JSON לא תקין") from None
            if "project_info" not in d or "client" not in d:
                raise ValueError("זה לא google-services.json (חסרים project_info / client)")
        self._set_secret("google_services", text.strip())
        return self.push_status()

    def set_service_account(self, text: str) -> dict:
        """The service account key of the Firebase project (for sending). Stored encrypted, never shown again."""
        if text.strip():
            try:
                d = json.loads(text)
            except ValueError:
                raise ValueError("קובץ JSON לא תקין") from None
            if d.get("type") != "service_account" or not d.get("private_key") or not d.get("client_email"):
                raise ValueError("זה לא מפתח service account של Firebase")
        self._set_secret("service_account", text.strip())
        self._fcm_token = ("", 0.0)
        return self.push_status()

    def push_status(self) -> dict:
        sa = self._secret("service_account")
        pid = ""
        if sa:
            try:
                pid = json.loads(sa).get("project_id", "")
            except ValueError:
                pass
        return {"google_services": bool(self.google_services()), "service_account": bool(sa), "project": pid,
                "devices": self.db.one("SELECT COUNT(*) c FROM device_tokens")["c"]}

    def _jwt(self, sa: dict) -> str:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
        now = int(time.time())
        head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        body = b64(json.dumps({"iss": sa["client_email"], "scope": FCM_SCOPE, "aud": sa.get("token_uri", "https://oauth2.googleapis.com/token"),
                               "iat": now, "exp": now + 3600}).encode())
        key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
        sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{head}.{body}.{b64(sig)}"

    async def _post(self, url: str, data=None, json_body=None, headers=None) -> tuple[int, dict]:
        if self.post_fn is not None:
            return await self.post_fn(url, data, json_body, headers)
        r = await self.hub.tg.client.post(url, data=data, json=json_body, headers=headers or {}, timeout=20)
        try:
            body = r.json()
        except Exception:  # noqa: BLE001
            body = {}
        return r.status_code, body

    async def _access_token(self, sa: dict) -> str:
        tok, exp = self._fcm_token
        if tok and exp - time.time() > 120:
            return tok
        code, body = await self._post(sa.get("token_uri", "https://oauth2.googleapis.com/token"),
                                      data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": self._jwt(sa)})
        if code != 200 or not body.get("access_token"):
            raise RuntimeError(f"Firebase לא נתן הרשאה ({code}): {str(body.get('error_description') or body.get('error') or '')[:120]}")
        self._fcm_token = (body["access_token"], time.time() + int(body.get("expires_in", 3600)))
        return body["access_token"]

    async def push(self, title: str, text: str, target: str = "all", url: str = "") -> dict:
        if not on("apk_push_fcm"):
            raise RuntimeError("התכונה כבויה כרגע")
        raw = self._secret("service_account")
        if not raw:
            raise RuntimeError("חסר מפתח service account של Firebase (🛰 ← אפליקציות)")
        sa = json.loads(raw)
        tok = await self._access_token(sa)
        api = f"https://fcm.googleapis.com/v1/projects/{sa['project_id']}/messages:send"
        sent = failed = 0
        for t in self.tokens(target)[:2000]:
            msg = {"message": {"token": t["token"], "notification": {"title": title[:80], "body": text[:400]},
                               "data": {"url": url[:300]} if url else {}, "android": {"priority": "high"}}}
            code, body = await self._post(api, json_body=msg, headers={"Authorization": f"Bearer {tok}"})
            if code == 200:
                sent += 1
                continue
            failed += 1
            status = str((body.get("error") or {}).get("status", ""))
            if code == 404 or status in ("NOT_FOUND", "UNREGISTERED", "INVALID_ARGUMENT"):
                self.drop_token(t["token"])                 # the app was removed: the token is gone for good
            else:
                self.db.x("UPDATE device_tokens SET fails=fails+1 WHERE token=?", (t["token"],), mark_dirty=False)
        return {"sent": sent, "failed": failed}

    # ================================================================ apk_deep_links: /.well-known/assetlinks.json
    def assetlinks(self) -> list[dict]:
        if not on("apk_deep_links"):
            return []
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.serialization import pkcs12
        from .security import decrypt
        out = []
        try:
            rows = self.db.q("SELECT package, url, keystore_enc FROM apk_apps WHERE keystore_enc!=''")
        except Exception:  # noqa: BLE001
            rows = []
        for r in rows:
            if not self.kind_of(r["url"]):
                continue
            try:
                ks = json.loads(decrypt(self.hub.s.secret_key, r["keystore_enc"]))
                _, cert, _ = pkcs12.load_key_and_certificates(base64.b64decode(ks["b64"]), ks["password"].encode())
                fp = ":".join(f"{b:02X}" for b in cert.fingerprint(hashes.SHA256()))
            except Exception as e:  # noqa: BLE001
                log.warning("assetlinks %s: %s", r["package"], e)
                continue
            out.append({"relation": ["delegate_permission/common.handle_all_urls"],
                        "target": {"namespace": "android_app", "package_name": r["package"], "sha256_cert_fingerprints": [fp]}})
        return out

    # ================================================================ rebuild the bot's apps after a native switch changed
    def bot_apps(self) -> list[dict]:
        try:
            rows = self.db.q("SELECT a.id, a.user_id, a.name, a.url, a.status, (SELECT b.code FROM apk_builds b WHERE b.app_id=a.id AND b.status='ok' "
                             "ORDER BY b.id DESC LIMIT 1) code, (SELECT b.created FROM apk_builds b WHERE b.app_id=a.id ORDER BY b.id DESC LIMIT 1) built "
                             "FROM apk_apps a")
        except Exception:  # noqa: BLE001
            try:
                rows = self.db.q("SELECT id, user_id, name, url, status, 0 code, 0 built FROM apk_apps")
            except Exception:  # noqa: BLE001
                rows = []
        return [dict(r, kind=self.kind_of(r["url"])) for r in rows if self.kind_of(r["url"])]

    def native_changed(self) -> bool:
        """A native switch changed since the last build of the bot's apps: they need a new version."""
        cur = ",".join(sorted(k for k in NATIVE if on(k)))
        return cur != (self.db.meta_get("apkx:native_built", "") or "")

    def mark_built(self) -> None:
        self.db.meta_set("apkx:native_built", ",".join(sorted(k for k in NATIVE if on(k))))
