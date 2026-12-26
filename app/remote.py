"""Everything you used to do on the server, from inside the bot.

* /login      - connect YOUR Telegram account (phone -> code on an inline keypad -> 2-step password). No make_session.py.
* /scanlogin  - 2.45.0: the same, for the SEPARATE scan account (a second Telegram account; never the personal one).
* /scanqr     - 2.48.0: the scan account by a QR code instead of a code: the bot shows the QR (renewed every ~30
                seconds, edited in place), the second account scans it in Settings -> Devices -> Link Desktop Device.
                No code has to arrive (Telegram did not deliver codes to a new number logging in from the bot).
* /setapi     - TG_API_ID / TG_API_HASH without touching environment variables.
* /settings   - change the common settings (toggles, limits) and keep them across restarts.
* /users      - allow / remove users; strangers' access requests arrive with Approve / Deny buttons.
* /autosync   - which groups are scanned at startup.
* /logs /diag - recent log lines and a diagnostics file, with secrets removed.
* /restart    - restart the bot process (with confirmation).

Secrets (api_hash, session, 2FA password, login code) are never echoed back, and the messages that carry them are deleted.
"""
import asyncio
import datetime
import json
import logging
import os
import re
import sys
import time
from collections import deque

from .security import decrypt, encrypt
from .telegram import TGError
from .tguser.manager import TgUserError

log = logging.getLogger("remote")

API_KEY = "tg_api_enc"
SETTINGS_KEY = "settings_json"
USERS_KEY = "allowed_dyn_json"
GROUPS_KEY = "sync_groups_json"
LOGIN_TTL = 600           # seconds before an unfinished login is dropped
QR_WAIT = 600             # 2.48.0: how long a QR login waits for the scan (the code itself is renewed every ~30s)
QR_BUTTON = "📷 חיבור עם QR"
REQUEST_COOLDOWN = 3600   # one access-request notification per stranger per hour
DENY_COOLDOWN = 7 * 86400

# name -> (kind, label, extra)   kinds: bool | int(lo,hi) | float(lo,hi) | choice(options) | str
SETTINGS = {
    "download_admin_only": ("bool", "הורדה מקישורים למנהלים בלבד", None),
    "video_admin_only": ("bool", "יצירת סרטונים למנהלים בלבד", None),
    "enable_downloads": ("bool", "הורדות מקישורים פעילות", None),
    "paid_models_for_all": ("bool", "גם משתמשים רגילים יכולים לבחור מודלים בתשלום", None),
    "apk_access": ("choice", "מי יכול לבנות APK (admins = מנהלים, users = כל המשתמשים המורשים)", ("admins", "users")),
    "music_youtube": ("choice", "שירים חדשים מיוטיוב (all = כל המורשים, admins = מנהלים, off = כבוי)",
                      ("all", "admins", "off")),
    "music_daily_quota": ("int", "שירים חדשים מיוטיוב ביום לכל משתמש (0 = ללא הגבלה, למנהלים אין הגבלה)", (0, 1000)),
    "dl_max_quality": ("choice", "איכות וידאו מקסימלית למשתמשים (למנהלים אין הגבלה)", ("360", "480", "720", "1080", "best")),
    "phone_save_shots": ("bool", "שמירת צילומי מסך של הטלפון", None),
    "phone_mode": ("choice", "מצב אישור בשליטה בטלפון", ("critical", "all")),
    "send_mode": ("choice", "אופן שליחת קבצים", ("copy", "document")),
    "max_download_mb": ("int", "גודל הורדה מקסימלי (MB)", (1, 2000)),
    "ai_rate_per_min": ("int", "הודעות AI בדקה לכל משתמש (0 = ללא הגבלה)", (0, 600)),
    "max_active_jobs": ("int", "משימות פעילות במקביל", (1, 10)),
    "context_messages": ("int", "הודעות הקשר ל-AI", (0, 50)),
    "ai_timeout": ("float", "זמן המתנה ל-AI (שניות)", (5, 300)),
    "phone_max_steps": ("int", "מקסימום צעדים בשליטה בטלפון", (1, 200)),
    "video_brand": ("str", "שם מותג על הסרטונים", None),
}
BOOL_TRUE = {"1", "true", "on", "yes", "כן", "פעיל", "דלוק"}
BOOL_FALSE = {"0", "false", "off", "no", "לא", "כבוי"}

SECRET_PATTERNS = [
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),            # bot tokens
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"),                    # OpenAI / LiteLLM style
    re.compile(r"\bgsk_[A-Za-z0-9]{12,}"),                     # Groq
    re.compile(r"\bcf(?:ut|at|k)_[A-Za-z0-9]{20,}"),            # Cloudflare (2.36.0)
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),                   # Google
    re.compile(r"\bxai-[A-Za-z0-9]{12,}"),                     # xAI
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),     # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9._-]{40,}"),                   # JWT-style tokens (TMDB read token)
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.I),
    re.compile(r"[A-Za-z0-9+/_=-]{100,}"),                     # session strings, long blobs
]


def redact(text: str, *known: str) -> str:
    for k in known:
        if k and len(k) >= 6:
            text = text.replace(k, "[הוסתר]")
    for p in SECRET_PATTERNS:
        text = p.sub("[הוסתר]", text)
    return text


class RingLog(logging.Handler):
    """Keeps the last N log lines in memory so /logs works without shell access."""

    def __init__(self, size: int = 600):
        super().__init__(logging.INFO)
        self.lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.lines.append(self.format(record))
        except Exception:  # noqa: BLE001
            pass


_ring: RingLog | None = None


def ring() -> RingLog:
    global _ring
    if _ring is None:
        _ring = RingLog()
        root = logging.getLogger()
        root.addHandler(_ring)
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
    return _ring


def _b(text, data):
    return {"text": text, "callback_data": data}


def _kb(rows):
    return {"inline_keyboard": rows}


class Remote:
    def __init__(self, hub, bot, exit_fn=None):
        self.hub = hub
        self.bot = bot
        self.s = hub.s
        self.db = hub.db
        self.exit_fn = exit_fn or (lambda: os._exit(0))
        self.login: dict[int, dict] = {}          # uid -> login state
        self._asked: dict[int, float] = {}        # stranger uid -> last notification time
        self._env_allowed = set(self.s.allowed_ids)
        self._env_groups = list(self.s.tg_sync_groups)
        ring()
        self.load()

    # ================================================================== persistence
    def load(self) -> None:
        """Apply what was saved from inside the bot on top of the environment variables."""
        try:
            saved = json.loads(self.db.meta_get(SETTINGS_KEY, "") or "{}")
            for name, val in saved.items():
                if name in SETTINGS:
                    setattr(self.s, name, val)
            self.s.allowed_ids = set(self._env_allowed) | set(json.loads(self.db.meta_get(USERS_KEY, "") or "[]"))
            extra = json.loads(self.db.meta_get(GROUPS_KEY, "") or "[]")
            self.s.tg_sync_groups = self._env_groups + [g for g in extra if g not in self._env_groups]
            raw = self.db.meta_get(API_KEY, "")
            if raw and not (self.s.tg_api_id and self.s.tg_api_hash):
                c = json.loads(decrypt(self.s.secret_key, raw))
                self.s.tg_api_id, self.s.tg_api_hash = int(c["id"]), c["hash"]
        except Exception as e:  # noqa: BLE001 - a corrupt saved value must never stop the bot from starting
            log.warning("could not load saved settings: %s", e)

    # ================================================================== API id / hash
    def set_api(self, api_id: str, api_hash: str) -> None:
        if not api_id.isdigit() or not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
            raise TgUserError("api_id הוא מספר, ו-api_hash הוא 32 תווים (0-9 ו-a-f). הם נמצאים ב-my.telegram.org ← API development tools.")
        self.db.meta_set(API_KEY, encrypt(self.s.secret_key, json.dumps({"id": int(api_id), "hash": api_hash})))
        self.s.tg_api_id, self.s.tg_api_hash = int(api_id), api_hash
        self.hub.tguser._client = None

    def api_ready(self) -> bool:
        return bool(self.s.tg_api_id and self.s.tg_api_hash)

    # ================================================================== Telegram login
    def _forget_login(self, uid: int) -> None:
        self.login.pop(uid, None)
        self.bot.pending.pop(uid, None)

    async def _drop_client(self, st: dict) -> None:
        c = st.get("client")
        if c is not None:
            try:
                await c.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def cancel_login(self, uid: int) -> None:
        st = self.login.get(uid)
        if st:
            task = st.get("task")
            if task is not None and not task.done() and task is not asyncio.current_task():
                task.cancel()
            await self._delete_qr(st)
            await self._drop_client(st)
        self._forget_login(uid)

    async def login_start(self, uid: int, chat: int, target: str = "me") -> None:
        """target "me": the personal account; "scan" (2.45.0): the separate scan account."""
        await self.cancel_login(uid)
        self.login[uid] = {"step": "phone", "chat": chat, "t": time.time(), "digits": "", "msg": 0,
                           "target": "scan" if target == "scan" else "me"}
        if not self.api_ready():
            self.login[uid]["step"] = "api"
            self.bot.pending[uid] = "login_api"
            return await self.bot._send(
                chat, "🔑 חיבור חשבון הטלגרם שלך\n\nקודם צריך api_id ו-api_hash (פעם אחת):\n"
                      "1. היכנס ל-my.telegram.org והתחבר עם המספר שלך\n2. API development tools ← צור אפליקציה (שם כלשהו)\n"
                      "3. שלח לי כאן את שני הערכים בהודעה אחת:\n\n12345678 0123456789abcdef0123456789abcdef\n\n"
                      "ההודעה תימחק מיד.", reply_markup=_kb([[_b("❌ ביטול", "lg:x")]]))
        await self._ask_phone(uid, chat)

    async def _ask_phone(self, uid: int, chat: int) -> None:
        st = self.login[uid]
        st["step"] = "phone"
        self.bot.pending[uid] = "login_phone"
        if st.get("target") == "scan":                       # 2.45.0: another number - never "send my number"
            return await self.bot._send(
                chat, "🧑‍💻 חיבור חשבון סריקה\n\nשלח את מספר הטלפון של החשבון השני (לא של החשבון שלך), עם קידומת מדינה, "
                      "למשל +972501234567.\nהקוד יגיע לאפליקציית טלגרם שבה החשבון השני מחובר (או ב-SMS).\n\n"
                      f"לא מגיע קוד? \"{QR_BUTTON}\": סורקים קוד מהחשבון השני, בלי קוד שצריך להגיע.",
                reply_markup={"keyboard": [[{"text": QR_BUTTON}], [{"text": "❌ ביטול חיבור"}]], "resize_keyboard": True,
                              "one_time_keyboard": True})
        await self.bot._send(
            chat, "📲 שלח את מספר הטלפון של החשבון (עם קידומת מדינה, למשל +972501234567),\nאו לחץ על הכפתור כדי לשלוח את המספר שלך.",
            reply_markup={"keyboard": [[{"text": "📲 שלח את המספר שלי", "request_contact": True}],
                                       [{"text": "❌ ביטול חיבור"}]],
                          "resize_keyboard": True, "one_time_keyboard": True})

    def _alive(self, uid: int) -> dict | None:
        st = self.login.get(uid)
        if st and time.time() - st["t"] > LOGIN_TTL:
            self._forget_login(uid)
            return None
        return st

    async def handle_text(self, uid: int, chat: int, kind: str, text: str, message_id: int | None) -> None:
        """Called for plain text while a login step is waiting. Always deletes the message (it may hold a secret)."""
        if message_id:
            try:
                await self.bot.tg.call("deleteMessage", chat_id=chat, message_id=message_id)
            except TGError:
                pass
        st = self._alive(uid)
        if text.strip() == QR_BUTTON:                          # 2.48.0: from the phone step
            return await self.qr_start(uid, chat, target=(st or {}).get("target", "scan"))
        if text.strip() in ("❌ ביטול חיבור", "ביטול"):
            await self.cancel_login(uid)
            return await self.bot._send(chat, "בוטל.", reply_markup={"remove_keyboard": True})
        if not st:
            return await self.bot._send(chat, "זמן החיבור פג. התחל מחדש עם /login", reply_markup={"remove_keyboard": True})
        try:
            if kind == "login_api":
                parts = text.split()
                if len(parts) != 2:
                    raise TgUserError("שלח שני ערכים עם רווח ביניהם: api_id ואז api_hash.")
                self.set_api(parts[0], parts[1])
                return await self._ask_phone(uid, chat)
            if kind == "login_phone":
                return await self.send_code(uid, chat, text)
            if kind == "login_code":
                st["digits"] = re.sub(r"\D", "", text)
                return await self.submit_code(uid, chat)
            if kind == "login_pw":
                return await self.submit_password(uid, chat, text)
        except TgUserError as e:
            await self.bot._send(chat, f"❌ {e}")

    async def handle_contact(self, uid: int, chat: int, contact: dict) -> None:
        if uid not in self.login or self.login[uid]["step"] != "phone":
            return
        phone = str(contact.get("phone_number", ""))
        try:
            await self.send_code(uid, chat, phone)
        except TgUserError as e:
            await self.bot._send(chat, f"❌ {e}")

    def _make_client(self):
        return self.hub.tguser.make_client("")

    async def send_code(self, uid: int, chat: int, phone: str) -> None:
        st = self.login[uid]
        phone = self.clean_phone(phone)
        if len(phone) < 8:
            raise TgUserError("מספר לא תקין. כתוב אותו עם קידומת מדינה, למשל +972501234567")
        try:
            if st.get("client") is None:
                st["client"] = self._make_client()
                await st["client"].connect()
            sent = await st["client"].send_code_request(phone)
        except Exception as e:  # noqa: BLE001
            raise TgUserError(self._login_error(e)) from None
        st.update(phone=phone, hash=sent.phone_code_hash, digits="", step="code", t=time.time(),
                  via=type(getattr(sent, "type", None)).__name__, next=type(getattr(sent, "next_type", None)).__name__)
        self.bot.pending[uid] = "login_code"
        await self.bot._send(chat, self._where(sent, st.get("target", "me"), phone), reply_markup={"remove_keyboard": True})
        await self._show_keypad(uid, chat, new=True)

    @staticmethod
    def clean_phone(raw: str) -> str:
        """2.47.4: an Israeli number written the local way (050-1234567, or 972 with the 0 left in) became "+0501234567" /
        "+9720501234567", which Telegram may read as ANOTHER number - and send the code to someone else's app. Now:
        00... -> +...; a local 0 number -> +972 without the 0; 9720... -> 972..."""
        text = (raw or "").strip()
        digits = re.sub(r"\D", "", text)
        plus = text.startswith("+")
        if not plus and digits.startswith("00"):
            digits = digits[2:]
        elif not plus and digits.startswith("0") and len(digits) in (9, 10):
            digits = "972" + digits[1:]
        if digits.startswith("9720"):
            digits = "972" + digits[4:]
        return "+" + digits

    @staticmethod
    def show_phone(phone: str) -> str:
        """+972501234567 -> +972 50-123-4567 (read back to the person, left to right)."""
        d = phone.lstrip("+")
        if d.startswith("972") and len(d) == 12:
            return f"\u2066+972 {d[3:5]}-{d[5:8]}-{d[8:]}\u2069"
        return f"\u2066{phone}\u2069"

    @staticmethod
    def _where(sent, target: str = "me", phone: str = "") -> str:
        """2.47.1: where Telegram REALLY sent the code (it was always "to your app", even when it went by SMS, a call or
        an e-mail, or to the other account), and what to do when it does not come."""
        t = type(getattr(sent, "type", None)).__name__
        other = target == "scan"
        acct = "החשבון השני" if other else "החשבון שלך"
        shown = Remote.show_phone(phone) if phone else ""
        if t == "SentCodeTypeApp":
            out = (f"📨 טלגרם שלחה את הקוד לאפליקציית טלגרם של {acct}" + (f" ({shown})" if shown else "")
                   + ", לצ'אט \"Telegram\" (עם וי כחול). לא ב-SMS.")
            if other:
                out += ("\n\nהקוד לא מגיע לחשבון שלך אלא לחשבון השני: באפליקציית טלגרם עוברים לחשבון השני "
                        "(תפריט הצד ← החץ ליד השם) ופותחים שם את הצ'אט \"Telegram\".\n"
                        "אם החשבון השני לא מחובר לשום אפליקציה, מחברים אותו קודם (תפריט הצד ← הוספת חשבון) ואז ‎/scanlogin שוב.")
        elif t in ("SentCodeTypeSms", "SentCodeTypeFirebaseSms"):
            out = (f"📱 הקוד נשלח ב-SMS למספר {phone}.\nאם ה-SMS לא מגיע: טלגרם לא תמיד שולחת SMS כשמתחברים מבוט. "
                   f"הדרך שתמיד עובדת: לחבר קודם את {acct} לאפליקציית טלגרם, ואז הקוד מגיע לשם.")
        elif t in ("SentCodeTypeSmsWord", "SentCodeTypeSmsPhrase"):
            out = f"📱 הקוד נשלח ב-SMS למספר {phone}, והפעם הוא מילה ולא מספר. לחץ \"📩 לא הגיע? לשלוח שוב\" כדי לקבל קוד במספרים."
        elif t == "SentCodeTypeCall":
            out = f"📞 טלגרם תתקשר למספר {phone} ותקריא את הקוד."
        elif t in ("SentCodeTypeFlashCall", "SentCodeTypeMissedCall"):
            n = int(getattr(sent.type, "length", 0) or 0)
            out = (f"📞 טלגרם תתקשר למספר {phone} ותנתק. הקוד הוא {n or 'כמה'} הספרות האחרונות של המספר שהתקשר.")
        elif t == "SentCodeTypeEmailCode":
            out = (f"📧 הקוד נשלח לאימייל של {acct} ({getattr(sent.type, 'email_pattern', '')}). "
                   "מקישים אותו בלוח המספרים כמו כל קוד.")
        elif t == "SentCodeTypeSetUpEmailRequired":
            return ("📧 טלגרם דורשת שלחשבון הזה יהיה אימייל לפני שנכנסים אליו ממכשיר חדש, ואת זה אי אפשר לסדר מהבוט.\n"
                    f"מתחברים קודם ל{acct} באפליקציית טלגרם (שם היא תבקש את האימייל), ואז שולחים שוב "
                    + ("‎/scanlogin." if other else "‎/login."))
        elif t == "SentCodeTypeFragmentSms":
            out = f"📱 זה מספר אנונימי: הקוד נמצא באתר Fragment ({getattr(sent.type, 'url', 'fragment.com')})."
        else:
            out = f"📨 טלגרם שלחה קוד ל{acct} (הצ'אט \"Telegram\" באפליקציה, או ב-SMS)."
        nxt = type(getattr(sent, "next_type", None)).__name__
        way = {"CodeTypeSms": "ב-SMS", "CodeTypeCall": "בשיחה", "CodeTypeFlashCall": "בשיחה", "CodeTypeMissedCall": "בשיחה",
               "CodeTypeFragmentSms": "ב-Fragment"}.get(nxt, "")
        wait = int(getattr(sent, "timeout", 0) or 0)
        if way:
            out += f"\nלא הגיע? הכפתור למטה שולח אותו {way}" + (f" (אפשר אחרי {wait} שניות)." if wait else ".")
        elif nxt in ("NoneType", ""):
            out += "\nטלגרם לא מציעה דרך אחרת (שיחה או SMS) לחשבון הזה, רק את זו."
        if shown:
            out += f"\n\nזה לא המספר של {acct}? ❌ ביטול ושולחים שוב את המספר הנכון."
        return out

    @staticmethod
    def _email_sign_in(phone: str, h: str, code: str):
        from telethon.tl.functions.auth import SignInRequest
        from telethon.tl.types import EmailVerificationCode
        return SignInRequest(phone_number=phone, phone_code_hash=h, email_verification=EmailVerificationCode(code=code))

    @staticmethod
    def _resend_request(phone: str, h: str):
        from telethon.tl.functions.auth import ResendCodeRequest
        return ResendCodeRequest(phone, h)

    async def _resend(self, st: dict):
        """The next way Telegram offers (SMS / a call); when none is left or the code expired, a new code from the start."""
        try:
            return await st["client"](self._resend_request(st["phone"], st["hash"]))
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ in ("SendCodeUnavailableError", "PhoneCodeExpiredError", "PhoneCodeHashEmptyError"):
                return await st["client"].send_code_request(st["phone"])
            raise

    def _keypad(self, st: dict) -> tuple[str, dict]:
        shown = "● " * len(st["digits"]) or "—"
        rows = [[_b(str(n), f"lg:d:{n}") for n in row] for row in ((1, 2, 3), (4, 5, 6), (7, 8, 9))]
        rows.append([_b("⌫", "lg:b"), _b("0", "lg:d:0"), _b("✅ שלח", "lg:ok")])
        nxt = st.get("next", "")                                    # 2.47.3: the button says how it will come
        label = ("📞 לקבל את הקוד בשיחה" if nxt in ("CodeTypeCall", "CodeTypeFlashCall", "CodeTypeMissedCall")
                 else "📱 לשלוח ב-SMS" if nxt == "CodeTypeSms" else "📩 לא הגיע? לשלוח שוב")
        rows.append([_b(label, "lg:re"), _b("❌ ביטול", "lg:x")])
        rows.append([_b("📷 במקום זה: חיבור עם QR", "lg:qr")])
        text = ("🔢 הקש את הקוד שקיבלת מטלגרם בלוח המספרים.\n"
                "(לא כותבים אותו בהודעה: טלגרם מבטל קוד שנשלח בצ'אט.)\n\n" + shown)
        return text, _kb(rows)

    async def _show_keypad(self, uid: int, chat: int, new: bool = False) -> None:
        st = self.login[uid]
        text, kb = self._keypad(st)
        if new or not st.get("msg"):
            res = await self.bot.tg.send_message(chat, text, reply_markup=kb)
            st["msg"] = (res or {}).get("message_id", 0) if isinstance(res, dict) else 0
        else:
            try:
                await self.bot.tg.call("editMessageText", chat_id=chat, message_id=st["msg"], text=text, reply_markup=kb)
            except TGError:
                pass

    async def submit_code(self, uid: int, chat: int) -> None:
        st = self.login[uid]
        if len(st["digits"]) < 4:
            raise TgUserError("הקוד קצר מדי.")
        c = st["client"]
        try:
            if st.get("via") == "SentCodeTypeEmailCode":            # 2.47.1: a code from the e-mail is checked as one
                await c(self._email_sign_in(st["phone"], st["hash"], st["digits"]))
            else:
                await c.sign_in(phone=st["phone"], code=st["digits"], phone_code_hash=st["hash"])
        except Exception as e:  # noqa: BLE001
            name = type(e).__name__
            if name == "SessionPasswordNeededError":
                st.update(step="password", t=time.time())
                self.bot.pending[uid] = "login_pw"
                return await self.bot._send(chat, "🔐 יש לחשבון אימות דו-שלבי. שלח את הסיסמה (ההודעה תימחק מיד).",
                                            reply_markup=_kb([[_b("❌ ביטול", "lg:x")]]))
            if name == "PhoneCodeExpiredError":
                st["digits"] = ""
                try:
                    sent = await c.send_code_request(st["phone"])
                    st["hash"] = sent.phone_code_hash
                except Exception as e2:  # noqa: BLE001
                    raise TgUserError(self._login_error(e2)) from None
                await self.bot._send(chat, "⌛ הקוד פג תוקף. שלחתי קוד חדש.")
                return await self._show_keypad(uid, chat, new=True)
            if name in ("PhoneCodeInvalidError", "PhoneCodeEmptyError"):
                st["digits"] = ""
                await self.bot._send(chat, "❌ הקוד שגוי. נסה שוב.")
                return await self._show_keypad(uid, chat, new=True)
            raise TgUserError(self._login_error(e)) from None
        await self._finish(uid, chat)

    # ------------------------------------------------------------------ 2.48.0: login by QR code
    async def qr_start(self, uid: int, chat: int, target: str = "scan") -> None:
        """Telegram's own QR login: no code has to arrive. The second account scans the picture in Settings -> Devices
        -> Link Desktop Device; the picture is renewed every ~30 seconds (edited in place) for up to 10 minutes."""
        if not self.api_ready():
            return await self.login_start(uid, chat, target)
        await self.cancel_login(uid)
        st = {"step": "qr", "chat": chat, "t": time.time(), "digits": "", "msg": 0, "target": "scan" if target == "scan" else "me"}
        self.login[uid] = st
        try:
            c = self._make_client()
            st["client"] = c
            await c.connect()
            st["qr"] = await c.qr_login()
        except Exception as e:  # noqa: BLE001
            await self.cancel_login(uid)
            return await self.bot._send(chat, f"❌ {self._login_error(e)}", reply_markup={"remove_keyboard": True})
        await self.bot._send(chat, self._qr_help(st), reply_markup={"remove_keyboard": True})
        await self._show_qr(st)
        st["task"] = asyncio.get_running_loop().create_task(self._qr_wait(uid, chat, st))

    @staticmethod
    def _qr_help(st: dict) -> str:
        other = st.get("target") == "scan"
        acct = "החשבון השני" if other else "החשבון"
        return ("📷 חיבור עם QR\n\n"
                "עם מסך נוסף: פותחים את התמונה שלמטה על המסך השני (מחשב, web.telegram.org, טאבלט), ובטלפון "
                f"עוברים ל{acct} ← הגדרות ← מכשירים ← \"קישור מכשיר\", וסורקים.\n\n"
                "עם טלפון אחד (מצילום מסך):\n"
                f"1. קודם פותחים ב{acct} את הסורק: הגדרות ← מכשירים ← \"קישור מכשיר\", ומשאירים אותו פתוח.\n"
                "2. חוזרים לכאן, לוחצים \"🔄 QR חדש עכשיו\" ומצלמים מסך מיד.\n"
                "3. חוזרים לסורק ← סמל הגלריה ← בוחרים את הצילום.\n"
                "כל QR תקף רק כ-30 שניות (טלגרם קובעת), ולכן מצלמים מיד אחרי \"QR חדש\". השעה שעליה כתובה על התמונה.\n\n"
                f"אם הטלפון כותב שהמכשיר חדש מדי: טלגרם מאשרת מכשיר חדש רק מ{acct} שמחובר כבר 24 שעות.")

    @staticmethod
    def _local(dt) -> str:
        try:
            from zoneinfo import ZoneInfo
            return dt.astimezone(ZoneInfo("Asia/Jerusalem")).strftime("%H:%M:%S")
        except Exception:  # noqa: BLE001
            try:
                return dt.astimezone(datetime.timezone(datetime.timedelta(hours=2))).strftime("%H:%M:%S")
            except Exception:  # noqa: BLE001
                return ""

    @classmethod
    def _qr_caption(cls, st: dict) -> str:
        who = "מהחשבון השני" if st.get("target") == "scan" else "מהחשבון"
        until = cls._local(getattr(st.get("qr"), "expires", None)) if st.get("qr") is not None else ""
        return (f"📷 סורקים {who}: הגדרות ← מכשירים ← קישור מכשיר"
                + (f"\n⏳ תקף עד {until} (כ-30 שניות). פג? \"🔄 QR חדש עכשיו\"" if until else ""))

    @staticmethod
    def _qr_kb() -> dict:
        return _kb([[_b("🔄 QR חדש עכשיו", "lg:qrnew")], [_b("❌ ביטול", "lg:x")]])

    async def _show_qr(self, st: dict) -> None:
        from . import qrimg
        chat = st["chat"]
        data = qrimg.png(st["qr"].url, scale=10)
        kb = self._qr_kb()
        if st.get("qr_msg"):
            try:
                await self.bot.tg.call_files("editMessageMedia", files={"qr": ("qr.png", data)}, chat_id=chat,
                                             message_id=st["qr_msg"], reply_markup=kb,
                                             media={"type": "photo", "media": "attach://qr", "caption": self._qr_caption(st)})
                return
            except Exception:  # noqa: BLE001 - a new picture instead
                await self._delete_qr(st)
        msg = await self.bot.tg.send_photo_bytes(chat, data, self._qr_caption(st), reply_markup=kb)
        st["qr_msg"] = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0

    async def _delete_qr(self, st: dict, *_a) -> None:
        mid = st.pop("qr_msg", 0) if st else 0
        if mid:
            try:
                await self.bot.tg.call("deleteMessage", chat_id=st["chat"], message_id=mid)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _qr_remaining(qr) -> float:
        try:
            return (qr.expires - datetime.datetime.now(tz=datetime.timezone.utc)).total_seconds()
        except Exception:  # noqa: BLE001
            return 0.0

    @staticmethod
    def _qr_left(qr) -> float:
        try:
            left = (qr.expires - datetime.datetime.now(tz=datetime.timezone.utc)).total_seconds()
        except Exception:  # noqa: BLE001
            left = 30.0
        return max(5.0, min(60.0, left))

    @staticmethod
    def _import_token(token: bytes):
        from telethon.tl.functions.auth import ImportLoginTokenRequest
        return ImportLoginTokenRequest(token)

    async def _qr_done(self, st: dict) -> bool:
        """After a scan Telegram answers the next export with "success" (or "go to DC n"). If the update that says
        "scanned" never reached us, this still finishes the login within one renewal."""
        resp = getattr(st["qr"], "_resp", None)
        name = type(resp).__name__
        c = st["client"]
        if name == "LoginTokenMigrateTo":
            await c._switch_dc(resp.dc_id)
            resp = await c(self._import_token(resp.token))
            name = type(resp).__name__
        if name == "LoginTokenSuccess":
            await c._on_login(resp.authorization.user)
            return True
        return False

    async def qr_renew(self, uid: int, chat: int) -> str:
        """2.48.1: a new QR right now, so a screenshot gets the whole half minute; the wait starts over for it."""
        st = self.login.get(uid)
        if not st or st.get("step") != "qr" or st.get("qr") is None:
            return "אין חיבור QR פעיל. שלח ‎/scanqr"
        task = st.get("task")
        if task is not None and not task.done():
            task.cancel()
        try:
            await st["qr"].recreate()
            if await self._qr_done(st):
                st["t"] = time.time()
                await self._delete_qr(st)
                await self._finish(uid, chat)
                return "מחובר"
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "SessionPasswordNeededError":
                await self._delete_qr(st)
                st.update(step="password", t=time.time())
                self.bot.pending[uid] = "login_pw"
                await self.bot._send(chat, "✅ נסרק. 🔐 יש לחשבון אימות דו-שלבי: שלח את הסיסמה (ההודעה תימחק מיד).",
                                     reply_markup=_kb([[_b("❌ ביטול", "lg:x")]]))
                return "סיסמה"
            await self.cancel_login(uid)
            await self.bot._send(chat, f"❌ {self._login_error(e)}")
            return "שגיאה"
        st["t"] = time.time()
        await self._show_qr(st)
        st["task"] = asyncio.get_running_loop().create_task(self._qr_wait(uid, chat, st))
        return "QR חדש: לצלם עכשיו"

    async def _qr_wait(self, uid: int, chat: int, st: dict) -> None:
        deadline = time.monotonic() + QR_WAIT
        try:
            while True:
                if self.login.get(uid) is not st:
                    return                                           # cancelled, or another login started
                try:
                    await st["qr"].wait(timeout=self._qr_left(st["qr"]))
                    break                                            # scanned and approved
                except asyncio.TimeoutError:
                    if self._qr_remaining(st["qr"]) > 2:
                        continue                                     # renewed by hand meanwhile: wait for that one
                    if time.monotonic() >= deadline:
                        await self.cancel_login(uid)
                        await self.bot._send(chat, "⌛ עברו 10 דקות בלי סריקה. להתחיל שוב: ‎/scanqr")
                        return
                    await st["qr"].recreate()
                    if await self._qr_done(st):                      # scanned, but the update did not come: done anyway
                        break
                    st["t"] = time.time()
                    await self._show_qr(st)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "SessionPasswordNeededError":     # scanned; the account also has a password
                await self._delete_qr(st)
                st.update(step="password", t=time.time())
                self.bot.pending[uid] = "login_pw"
                await self.bot._send(chat, "✅ נסרק. 🔐 יש לחשבון אימות דו-שלבי: שלח את הסיסמה (ההודעה תימחק מיד).",
                                     reply_markup=_kb([[_b("❌ ביטול", "lg:x")]]))
                return
            await self.cancel_login(uid)
            await self.bot._send(chat, f"❌ {self._login_error(e)}")
            return
        await self._delete_qr(st)
        st["t"] = time.time()
        st.pop("task", None)
        try:
            await self._finish(uid, chat)
        except Exception as e:  # noqa: BLE001
            log.warning("qr login finish: %s", e)
            await self.bot._send(chat, f"❌ {self._login_error(e)}")

    async def submit_password(self, uid: int, chat: int, password: str) -> None:
        st = self.login[uid]
        try:
            await st["client"].sign_in(password=password.strip("\n"))
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "PasswordHashInvalidError":
                return await self.bot._send(chat, "❌ הסיסמה שגויה. נסה שוב.")
            raise TgUserError(self._login_error(e)) from None
        await self._finish(uid, chat)

    async def _finish_scan(self, uid: int, chat: int) -> None:
        """2.45.0: the scan account. Never the personal account (the same person twice would put everything back on it)."""
        st = self.login[uid]
        c = st["client"]
        me = await c.get_me()
        mine = await self.hub.tguser.status() if self.hub.tguser.configured() else {}
        if mine.get("id") and int(mine["id"]) == int(getattr(me, "id", 0) or 0):
            try:
                await c.log_out()                             # only this new login goes; the personal account stays connected
            except Exception:  # noqa: BLE001
                pass
            self._forget_login(uid)
            return await self.bot._send(chat, "❌ זה החשבון האישי שלך. חשבון סריקה צריך להיות חשבון טלגרם אחר, עם מספר אחר.",
                                        reply_markup=self.bot.main_keyboard(True))
        su = self.hub.g2.scan_user
        su.set_session(c.session.save())
        gov = getattr(self.hub, "governor", None)
        from . import features as _f
        if gov is not None and _f.on("tg_governor"):
            gov.wrap(c)
        su._client = c                                        # connected already: no second login
        self._forget_login(uid)
        name = " ".join(x for x in (getattr(me, "first_name", ""), getattr(me, "last_name", "")) if x)
        await self.bot._send(chat, f"✅ חשבון הסריקה חובר: {name}\n"
                                   "עכשיו הוא נכנס לבד למחסן ולקבוצות ולערוצי המקור, לאט, ומשם מעביר קבצים ישר למחסן.\n"
                                   "המצב: /scanaccount", reply_markup=self.bot.main_keyboard(True))
        ss = getattr(self.hub, "scansetup", None)
        if ss is not None:
            import asyncio
            asyncio.get_running_loop().create_task(ss.after_login(chat))

    async def _finish(self, uid: int, chat: int) -> None:
        st = self.login[uid]
        if st.get("target") == "scan":
            return await self._finish_scan(uid, chat)
        c = st["client"]
        session = c.session.save()
        tgu = self.hub.tguser
        tgu.set_session(session)
        tgu._client = c                      # keep the connected client, no second login needed
        self._forget_login(uid)
        st2 = await tgu.status()
        await self.bot._send(chat, "✅ החשבון חובר" + (f": {st2['name']} @{st2['username']}" if st2.get("connected") else "")
                             + "\nהסשן נשמר מוצפן במסד הנתונים. עכשיו אפשר /groups ו-/syncgroup.\n"
                               "כדי לנתק בכל רגע: /logout",
                             reply_markup=self.bot.main_keyboard(True))
        await tgu.resume_live()

    def _login_error(self, e: Exception) -> str:
        name = type(e).__name__
        known = {
            "PhoneNumberInvalidError": "מספר הטלפון לא תקין.",
            "PhoneNumberBannedError": "המספר הזה חסום בטלגרם.",
            "PhoneNumberFloodError": "יותר מדי ניסיונות עם המספר הזה. נסה שוב מאוחר יותר.",
            "ApiIdInvalidError": "api_id או api_hash שגויים. שלח /setapi מחדש.",
            "PasswordHashInvalidError": "הסיסמה שגויה.",
            "SessionPasswordNeededError": "נדרשת סיסמת אימות דו-שלבי.",
            "SendCodeUnavailableError": "טלגרם כבר שלחה את הקוד בכל הדרכים שיש לה. חכה כמה דקות ונסה שוב מההתחלה.",
            "PhoneCodeExpiredError": "הקוד פג תוקף. לחץ \"📩 לא הגיע? לשלוח שוב\" או התחל מחדש.",
            "AuthTokenExpiredError": "ה-QR פג תוקף לפני הסריקה. לחץ \"🔄 QR חדש עכשיו\" ומיד צלם וסרוק.",
        }
        if name in known:
            return known[name]
        if name == "FloodWaitError":
            return f"טלגרם ביקש להמתין {getattr(e, 'seconds', '?')} שניות לפני ניסיון נוסף."
        if name == "ImportError" or isinstance(e, ImportError):
            return "הספרייה telethon לא מותקנת בשרת (pip install telethon)."
        return f"החיבור נכשל ({name}). נסה שוב או שלח /login מחדש."

    async def on_login_callback(self, uid: int, chat: int, data: str) -> str:
        """lg:d:<n> | lg:b | lg:ok | lg:re | lg:x | lg:out | lg:outyes"""
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        if act == "out":
            await self.bot._send(chat, "⚠️ לנתק את החשבון? הסשן יימחק והבוט לא יוכל לקרוא קבוצות עד חיבור מחדש.",
                                 reply_markup=_kb([[_b("✅ כן, נתק", "lg:outyes"), _b("❌ ביטול", "lg:x")]]))
            return ""
        if act == "outyes":
            return await self.logout(chat)
        if act == "x":
            await self.cancel_login(uid)
            await self.bot._send(chat, "בוטל.", reply_markup={"remove_keyboard": True})
            return "בוטל"
        if act == "re0":
            await self.login_start(uid, chat, target=(self.login.get(uid) or {}).get("target", "me"))
            return ""
        if act == "qr":                                              # 2.48.0
            await self.qr_start(uid, chat, target=(self.login.get(uid) or {}).get("target", "scan"))
            return "QR"
        if act == "qrnew":                                           # 2.48.1: a fresh QR now (the full ~30 seconds)
            return await self.qr_renew(uid, chat)
        st = self._alive(uid)
        if not st or st.get("step") != "code":
            return "אין חיבור פעיל. שלח /login"
        try:
            if act == "d" and len(parts) > 2 and parts[2].isdigit() and len(st["digits"]) < 8:
                st["digits"] += parts[2]
            elif act == "b":
                st["digits"] = st["digits"][:-1]
            elif act == "re":                                       # 2.47.1: the next way (SMS / a call), and where it went
                sent = await self._resend(st)
                st.update(hash=getattr(sent, "phone_code_hash", "") or st["hash"], digits="",
                          via=type(getattr(sent, "type", None)).__name__, next=type(getattr(sent, "next_type", None)).__name__)
                await self.bot._send(chat, self._where(sent, st.get("target", "me"), st.get("phone", "")))
                await self._show_keypad(uid, chat, new=True)
                return "נשלח שוב"
            elif act == "ok":
                await self.submit_code(uid, chat)
                return ""
            await self._show_keypad(uid, chat)
        except TgUserError as e:
            await self.bot._send(chat, f"❌ {e}")
        except Exception as e:  # noqa: BLE001
            await self.bot._send(chat, f"❌ {self._login_error(e)}")
        return ""

    async def logout(self, chat: int) -> str:
        tgu = self.hub.tguser
        if self.s.tg_user_session:
            await self.bot._send(chat, "ℹ️ הסשן מוגדר במשתנה TG_USER_SESSION בשרת, ולכן אי אפשר לנתק אותו מכאן. "
                                       "הסר אותו מהגדרות השרת.")
            return ""
        try:
            if tgu.session_string():
                c = await tgu.client()
                await c.log_out()                 # also removes this device from your Telegram "active sessions"
        except Exception as e:  # noqa: BLE001
            log.info("log_out failed (clearing locally anyway): %s", type(e).__name__)
        tgu.clear_session()
        await self.bot._send(chat, "🚪 החשבון נותק והסשן נמחק. לחיבור מחדש: /login")
        return "נותק"

    # ================================================================== settings
    def _fmt(self, name: str) -> str:
        v = getattr(self.s, name)
        return ("פעיל" if v else "כבוי") if SETTINGS[name][0] == "bool" else str(v if v != "" else "—")

    def apply_setting(self, name: str, raw: str):
        if name not in SETTINGS:
            raise ValueError("הגדרה לא מוכרת. הרשימה: /settings")
        kind, _label, extra = SETTINGS[name]
        raw = raw.strip()
        if kind == "bool":
            if raw.lower() in BOOL_TRUE:
                val = True
            elif raw.lower() in BOOL_FALSE:
                val = False
            else:
                raise ValueError("ערך חוקי: on או off")
        elif kind in ("int", "float"):
            try:
                val = int(raw) if kind == "int" else float(raw)
            except ValueError:
                raise ValueError("צריך מספר.") from None
            if not extra[0] <= val <= extra[1]:
                raise ValueError(f"הטווח המותר: {extra[0]} עד {extra[1]}")
        elif kind == "choice":
            if raw.lower() not in extra:
                raise ValueError("האפשרויות: " + ", ".join(extra))
            val = raw.lower()
        else:
            val = raw[:60]
        setattr(self.s, name, val)
        saved = json.loads(self.db.meta_get(SETTINGS_KEY, "") or "{}")
        saved[name] = val
        self.db.meta_set(SETTINGS_KEY, json.dumps(saved, ensure_ascii=False))
        return val

    def settings_screen(self) -> tuple[str, dict]:
        lines = ["⚙️ הגדרות (נשמרות גם אחרי הפעלה מחדש)\n"]
        rows = []
        for name, (kind, label, extra) in SETTINGS.items():
            lines.append(f"• {label}: {self._fmt(name)}")
            if kind == "bool":
                rows.append([_b(f"{'✅' if getattr(self.s, name) else '⬜'} {label}", f"ad:tog:{name}")])
            elif kind == "choice":
                rows.append([_b(f"🔁 {label}: {self._fmt(name)}", f"ad:tog:{name}")])
        lines.append("\nלמספרים וטקסט: /set שם ערך   למשל: /set max_download_mb 800")
        lines.append("שמות ההגדרות: " + ", ".join(n for n, v in SETTINGS.items() if v[0] not in ("bool",)))
        rows.append([_b("⬅️ חזרה", "ad:back")])
        return "\n".join(lines), _kb(rows)

    def toggle(self, name: str) -> str:
        if name not in SETTINGS:
            return "הגדרה לא מוכרת"
        kind, _l, extra = SETTINGS[name]
        if kind == "bool":
            self.apply_setting(name, "off" if getattr(self.s, name) else "on")
        elif kind == "choice":
            cur = getattr(self.s, name)
            self.apply_setting(name, extra[(extra.index(cur) + 1) % len(extra)] if cur in extra else extra[0])
        return "עודכן"

    # ================================================================== users
    def _dyn_users(self) -> list[int]:
        return sorted(json.loads(self.db.meta_get(USERS_KEY, "") or "[]"))

    def allow(self, uid: int) -> None:
        dyn = set(self._dyn_users()) | {uid}
        self.db.meta_set(USERS_KEY, json.dumps(sorted(dyn)))
        self.s.allowed_ids.add(uid)

    def disallow(self, uid: int) -> str:
        if uid in self.s.admin_ids:
            return "זה מנהל. מנהלים מוגדרים רק ב-ADMIN_IDS בשרת (בכוונה, כדי שאף אחד לא יוכל להעלות הרשאות)."
        dyn = set(self._dyn_users()) - {uid}
        self.db.meta_set(USERS_KEY, json.dumps(sorted(dyn)))
        if uid in self._env_allowed:
            return "המשתמש מוגדר ב-ALLOWED_USER_IDS בשרת, ולכן אי אפשר להסיר אותו מכאן."
        self.s.allowed_ids.discard(uid)
        return "✅ ההרשאה הוסרה."

    def users_text(self) -> str:
        admins = ", ".join(map(str, sorted(self.s.admin_ids))) or "—"
        dyn = self._dyn_users()
        env = sorted(self._env_allowed - set(dyn))
        return (f"👤 מנהלים: {admins}\n👥 מורשים (מהשרת): {', '.join(map(str, env)) or '—'}\n"
                f"➕ מורשים (שהוספת כאן): {', '.join(map(str, dyn)) or '—'}\n\n"
                "/allow מזהה | /disallow מזהה\nמי שאין לו הרשאה ושולח הודעה לבוט, אתה מקבל בקשה עם כפתורי אישור וחסימה.")

    async def access_request(self, m: dict) -> None:
        """A stranger wrote to the bot: tell the admins once, with Approve / Deny buttons."""
        u = m.get("from", {})
        uid = u.get("id")
        now = time.time()
        last = self._asked.get(uid, 0)
        denied = float(self.db.meta_get(f"denied:{uid}", "0") or 0)
        if now - last < REQUEST_COOLDOWN or now - denied < DENY_COOLDOWN:
            return
        self._asked[uid] = now
        name = " ".join(x for x in (u.get("first_name", ""), u.get("last_name", "")) if x) or "?"
        who = f"{name} (@{u['username']})" if u.get("username") else name
        for admin in self.s.admin_ids:
            try:
                await self.bot.tg.send_message(
                    admin, f"🔔 בקשת גישה לבוט\n{who}\nמזהה: {uid}",
                    reply_markup=_kb([[_b("✅ אשר", f"ad:allow:{uid}"), _b("⛔ חסום", f"ad:deny:{uid}")]]))
            except TGError:
                pass

    def deny(self, uid: int) -> None:
        self.db.meta_set(f"denied:{uid}", str(time.time()))

    # ================================================================== groups for startup autosync
    def groups_text(self) -> str:
        extra = json.loads(self.db.meta_get(GROUPS_KEY, "") or "[]")
        return ("🔄 קבוצות שנסרקות אוטומטית בכל הפעלה:\n" +
                ("\n".join(f"• {g}" + ("" if g in extra else "  (מהשרת)") for g in self.s.tg_sync_groups) or "—") +
                "\n\n/autosync add קבוצה | /autosync remove קבוצה\n(קבוצה = מזהה, @שם או קישור)")

    def autosync(self, action: str, ref: str) -> str:
        extra = json.loads(self.db.meta_get(GROUPS_KEY, "") or "[]")
        if action == "add" and ref:
            if ref not in extra and ref not in self.s.tg_sync_groups:
                extra.append(ref)
            self.s.tg_sync_groups = self._env_groups + [g for g in extra if g not in self._env_groups]
        elif action == "remove" and ref:
            if ref in self._env_groups:
                return "הקבוצה הזו מוגדרת בשרת (TG_SYNC_GROUPS), לא אפשר להסיר אותה מכאן."
            extra = [g for g in extra if g != ref]
            self.s.tg_sync_groups = self._env_groups + extra
        else:
            return self.groups_text()
        self.db.meta_set(GROUPS_KEY, json.dumps(extra, ensure_ascii=False))
        return "✅ עודכן.\n\n" + self.groups_text()

    # ================================================================== logs / diag / restart
    def _known_secrets(self) -> list[str]:
        out = [self.s.bot_token, self.s.secret_key, self.s.tg_api_hash, self.s.tg_user_session]
        try:
            out.append(self.hub.tguser.session_string())
        except Exception:  # noqa: BLE001
            pass
        return [x for x in out if x]

    def logs_text(self, n: int = 60) -> str:
        n = min(max(n, 5), 400)
        return redact("\n".join(list(ring().lines)[-n:]), *self._known_secrets()) or "אין עדיין שורות לוג."

    async def diag_report(self) -> str:
        from .doctor import run_doctor
        s = self.s
        try:
            doctor = await run_doctor(s, self.bot.tg, online=True)
        except Exception as e:  # noqa: BLE001
            doctor = f"(בדיקת התקינות נכשלה: {type(e).__name__})"
        tgu = self.hub.tguser
        acct = await tgu.status() if tgu.configured() else {"connected": False, "error": "לא מוגדר"}
        jobs = {r["status"]: r["n"] for r in self.db.q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")} \
            if self._has_table("jobs") else {}
        lines = [
            f"TG Free Hub diag · {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"python {sys.version.split()[0]} · גרסה פעילה {self.hub.selfdev.active_label()}",
            f"מסד נתונים: {s.db_path}",
            "", "== הגדרות ==",
            *[f"{n} = {self._fmt(n)}" for n in SETTINGS],
            f"api_id/api_hash: {'כן' if self.api_ready() else 'לא'} · סשן חשבון: "
            f"{'מחובר כ-' + acct.get('name', '?') if acct.get('connected') else 'לא מחובר (' + str(acct.get('error', ''))[:80] + ')'}",
            f"מנהלים: {len(s.admin_ids)} · מורשים: {len(s.allowed_ids)} · קבוצות לסנכרון: {len(s.tg_sync_groups)}",
            f"משימות: {jobs or '—'}",
            "", "== בדיקת תקינות ==", doctor,
            "", "== לוג אחרון ==", self.logs_text(120),
        ]
        return redact("\n".join(lines), *self._known_secrets())

    def _has_table(self, name: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))

    async def send_diag(self, chat: int) -> None:
        data = (await self.diag_report()).encode("utf-8")
        await self.bot.tg.send_document_bytes(chat, time.strftime("diag-%Y%m%d-%H%M.txt"), data,
                                              "קובץ אבחון. הסודות הוסרו ממנו.")

    async def restart(self, chat: int) -> None:
        self.db.meta_set("restart_notify", str(chat))
        await self.bot._send(chat, "🔄 מפעיל מחדש… אחזור תוך כמה שניות. (עובד ב-Railway, Render, Docker וב-Termux עם termux_run.sh. "
                                   "אם הבוט רץ ידנית בלי מפעיל אוטומטי, הוא יישאר כבוי.)")
        self.exit_fn()

    async def announce_restart(self) -> None:
        """After a restart that was requested from the bot: say that we are back."""
        chat = self.db.meta_get("restart_notify", "")
        if chat:
            self.db.meta_set("restart_notify", "")
            try:
                await self.bot.tg.send_message(int(chat), "✅ חזרתי. הכול פועל.")
            except (TGError, ValueError):
                pass
