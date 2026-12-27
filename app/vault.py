"""vault_group (2.31.0): the storage group in Telegram. One private group with topics (forum), so as much as possible
is kept in Telegram and not on the server.

Setting it up: make the bot an admin of a group with topics (permissions: manage topics, delete and pin messages).
The bot asks "זו קבוצת המחסן?", and after "כן" it opens the topics by itself:
📣 הודעות ועדכונים · 🎬 סרטים · 📺 סדרות · 🎵 מוזיקה · 💬 כתוביות · 🖼 תמונות · 🗄 גיבויים · 📱 APK
and pins a control message (🔄 רענון, ♊ כפילויות) in 📣.

* Every report of the storage (progress, scan summaries, new titles, deleted files, Telegram limits, backups,
  errors) goes to 📣. A progress message is edited in place, never sent again and again.
* Files: video downloads -> 🎬 / 📺, audio -> 🎵, subtitles -> 💬, previews -> 🖼, backups (encrypted) -> 🗄, APK -> 📱.
* Link cache: a link that was downloaded once is sent again from the storage group at once (copyMessage, any size).
* A bot may send about 20 messages a minute to one group, so everything sent there goes through one paced queue.
* The old storage channels (movies / songs) keep working; only new files go to the group.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time

from . import features
from .telegram import TGError

log = logging.getLogger("vault")

KEY = "vault_group"
CACHE_KEY = "vault_link_cache"
META = "vault:group"
TOPICS = [("news", "📣 הודעות ועדכונים", 0x6FB9F0), ("movies", "🎬 סרטים", 0xFF93B2), ("series", "📺 סדרות", 0xCB86DB),
          ("music", "🎵 מוזיקה", 0x8EEE98), ("subs", "💬 כתוביות", 0xFFD67E), ("photos", "🖼 תמונות", 0x6FB9F0),
          ("backups", "🗄 גיבויים", 0xFB6F5F), ("apk", "📱 APK", 0x8EEE98)]
TOPIC_HE = {k: t for k, t, _ in TOPICS}
NEEDED = {"can_manage_topics": "ניהול נושאים", "can_delete_messages": "מחיקת הודעות", "can_pin_messages": "הצמדת הודעות"}
SEND_GAP = 3.1           # 20 messages a minute to one group
SERIES = re.compile(r"(?:\bS\d{1,2}\s*E\d{1,3}\b|\bעונה\s*\d+|\bפרק\s*\d+|\b\d{1,2}x\d{2}\b)", re.I)
SUB_EXT = (".srt", ".ass", ".ssa", ".vtt", ".sub")
SCHEMA = """
CREATE TABLE IF NOT EXISTS link_cache(          -- 2.31.0: a link downloaded once, kept in the storage group
  key TEXT PRIMARY KEY,
  chat_id INTEGER NOT NULL,
  msg_id INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'document',
  name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS vault_files(          -- what the bot put in the storage group, by topic
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  topic TEXT NOT NULL,
  chat_id INTEGER NOT NULL,
  msg_id INTEGER NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  ref TEXT NOT NULL DEFAULT '',
  added REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vault_ref ON vault_files(ref);
CREATE TABLE IF NOT EXISTS vault_thumbs(         -- previews of videos from the groups, kept in 🖼
  movie_id INTEGER PRIMARY KEY,
  file_id TEXT NOT NULL,
  msg_id INTEGER NOT NULL DEFAULT 0
);
"""

BACKUP_MAGIC = b"TGFHB1"


def encrypt_backup(secret: str, data: bytes) -> bytes:
    """AES-GCM with a key made from SECRET_KEY: the backup holds settings and keys."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = hashlib.sha256(("backup:" + secret).encode()).digest()
    nonce = os.urandom(12)
    return BACKUP_MAGIC + nonce + AESGCM(key).encrypt(nonce, data, BACKUP_MAGIC)


def decrypt_backup(secret: str, blob: bytes) -> bytes:
    if not blob.startswith(BACKUP_MAGIC):
        return blob
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = hashlib.sha256(("backup:" + secret).encode()).digest()
    n = len(BACKUP_MAGIC)
    try:
        return AESGCM(key).decrypt(blob[n:n + 12], blob[n + 12:], BACKUP_MAGIC)
    except Exception as e:  # noqa: BLE001
        raise ValueError("לא הצלחתי לפענח את הגיבוי. הוא הוצפן ב-SECRET_KEY אחר.") from e


def route(kind: str, name: str = "", caption: str = "") -> str:
    """Which topic a file goes to."""
    n = (name or "").lower()
    if n.endswith(SUB_EXT):
        return "subs"
    if n.endswith(".apk"):
        return "apk"
    if kind in ("audio", "voice") or n.endswith((".mp3", ".m4a", ".opus", ".ogg", ".flac", ".wav")):
        return "music"
    if kind == "photo" or n.endswith((".jpg", ".jpeg", ".png", ".webp")):
        return "photos"
    if kind == "backup" or ".db" in n and ("backup" in n or n.endswith((".db", ".db.gz", ".enc"))):
        return "backups"
    if SERIES.search(name or "") or SERIES.search(caption or ""):
        return "series"
    return "movies"


class Vault:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.offers: dict[int, str] = {}
        self._last_send = 0.0
        self._send_lock: asyncio.Lock | None = None
        self._news_ids: dict[str, int] = {}
        self._thumbs: dict[int, bytes] = {}

    # ------------------------------------------------------------------ state
    @staticmethod
    def enabled() -> bool:
        return features.on(KEY)

    def info(self) -> dict:
        try:
            return json.loads(self.db.meta_get(META, "") or "{}")
        except ValueError:
            return {}

    def _save(self, info: dict) -> None:
        self.db.meta_set(META, json.dumps(info, ensure_ascii=False))

    def chat_id(self) -> int | None:
        i = self.info()
        return int(i["chat_id"]) if self.enabled() and i.get("chat_id") else None

    def ready(self) -> bool:
        i = self.info()
        return bool(self.chat_id() and i.get("topics"))

    def topic(self, name: str) -> int | None:
        t = (self.info().get("topics") or {}).get(name)
        return int(t) if t else None

    def is_vault(self, chat_id) -> bool:
        i = self.info()
        return bool(i.get("chat_id")) and int(i["chat_id"]) == chat_id

    # ------------------------------------------------------------------ pacing (20 messages a minute)
    async def _pace(self) -> None:
        if self._send_lock is None:
            self._send_lock = asyncio.Lock()
        async with self._send_lock:
            wait = self._last_send + SEND_GAP - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_send = time.monotonic()

    async def call(self, method: str, **p):
        """A send to the storage group, through the queue. Telegram's own wait (429) is waited out once."""
        if method.startswith(("send", "copy", "forward")):
            await self._pace()
        try:
            return await self.hub.tg.call(method, **p)
        except TGError as e:
            if e.code == 429 and e.retry_after and e.retry_after <= 120:
                await asyncio.sleep(e.retry_after + 1)
                return await self.hub.tg.call(method, **p)
            raise

    # ------------------------------------------------------------------ setting up
    async def on_my_chat_member(self, upd: dict) -> bool:
        """The bot became an admin of a group with topics -> ask the admin who did it. True when handled here."""
        if not self.enabled():
            return False
        chat = upd.get("chat") or {}
        if chat.get("type") != "supergroup":
            return False
        who = (upd.get("from") or {}).get("id")
        new = upd.get("new_chat_member") or {}
        cid, title = chat.get("id"), chat.get("title", "") or "קבוצה"
        if new.get("status") in ("left", "kicked"):
            if self.is_vault(cid):
                info = self.info()
                info["chat_id"] = 0
                self._save(info)
                await self.hub.notify_admins(f"⚠️ הבוט הוסר מקבוצת המחסן «{title}». קבצים חדשים יישלחו כרגיל עד שתגדירו "
                                             "קבוצה חדשה. מה שכבר נשמר שם נשאר בקבוצה.")
            return True
        if new.get("status") != "administrator" or not who or not self.hub.is_admin(who):
            return False
        if not chat.get("is_forum"):
            await self.hub.tg.send_message(who, f"הוספת אותי כמנהל בקבוצה «{title}». כדי שתשמש כקבוצת מחסן צריך "
                                                "להפעיל בה נושאים (הגדרות הקבוצה ← נושאים), ואז להוסיף אותי שוב.")
            return True
        missing = [he for k, he in NEEDED.items() if not new.get(k)]
        self.offers[cid] = title
        text = f"📦 זו קבוצת המחסן?\n«{title}»\n\nהבוט יפתח בה נושאים לסרטים, סדרות, מוזיקה, כתוביות, תמונות, גיבויים ו-APK."
        if missing:
            text += "\n\n⚠️ חסרות לי הרשאות: " + ", ".join(missing) + ". אפשר לאשר עכשיו ולהוסיף אותן אחר כך."
        await self.hub.tg.send_message(who, text, reply_markup={"inline_keyboard": [[
            {"text": "✅ כן, זו קבוצת המחסן", "callback_data": f"vt:yes:{cid}"},
            {"text": "❌ לא", "callback_data": f"vt:no:{cid}"}]]})
        return True

    async def setup(self, chat_id: int, title: str) -> dict:
        """Open the topics that are missing and pin the control message. Safe to run again."""
        info = self.info()
        if int(info.get("chat_id") or 0) != int(chat_id):
            info = {"chat_id": int(chat_id), "title": title, "topics": {}, "control": 0, "since": time.time()}
        topics = dict(info.get("topics") or {})
        for key, name, color in TOPICS:
            if topics.get(key):
                continue
            r = await self.call("createForumTopic", chat_id=chat_id, name=name, icon_color=color)
            topics[key] = int(r["message_thread_id"])
            info["topics"] = topics
            self._save(info)
        info["topics"] = topics
        self._save(info)
        await self.control_message(pin=True)
        return self.info()

    def control_text(self, extra: str = "") -> str:
        st = self.stats()
        lines = ["🎛 לוח הבקרה של המחסן", f"📦 {st['files']:,} קבצים נשמרו כאן · ♻️ {st['links']:,} קישורים במטמון"]
        if extra:
            lines += ["", extra]
        lines.append(f"\nעודכן: {time.strftime('%d/%m %H:%M')}")
        return "\n".join(lines)

    def control_rows(self) -> list:
        rows = [[{"text": "🔄 רענון", "callback_data": "vt:refresh"}]]
        if features.on("vault_duplicates"):
            rows.append([{"text": "♊ הראה לי כפילויות", "callback_data": "vt:dups"}])
        sp = getattr(self.hub, "speed", None)
        row2 = []
        if features.on("vault_speed") and sp is not None:                       # 2.40.0
            row2.append({"text": f"מהירות: {sp.label()}", "callback_data": "sp:show"})
        if features.on("vault_smart_dedupe") or features.on("caption_links_clean"):
            row2.append({"text": "🧹 ניקוי כפולים", "callback_data": "dd:show"})
        if row2:
            rows.append(row2)
        if features.on("scan_live_banner") and features.on("scan_select"):              # 2.40.4
            rows.append([{"text": "🔍 סריקה מלאה", "callback_data": "ss:pm"}])
        if features.on("added_digest"):                                                 # 2.43.0
            rows.append([{"text": "🍿 מה נוסף", "callback_data": "ag:menu"}])
        vc = getattr(self.hub, "vault_copy", None)
        if vc is not None:                                                              # 2.49.0: ⏸ / ▶️, 🤖
            rows.append([vc.pause_button(), {"text": "🤖 צוות המחסן", "callback_data": "crew:show"}])
        return rows

    async def control_message(self, pin: bool = False, extra: str = "") -> int | None:
        info = self.info()
        cid, thread = self.chat_id(), self.topic("news")
        if not cid:
            return None
        mid = int(info.get("control") or 0)
        text, kb = self.control_text(extra), {"inline_keyboard": self.control_rows()}
        if mid:
            try:
                await self.hub.tg.call("editMessageText", chat_id=cid, message_id=mid, text=text, reply_markup=kb)
                return mid
            except TGError as e:
                if "not modified" in e.description:
                    return mid
                mid = 0
                pin = True                                   # 2.36.0: a banner that was deleted comes back pinned
        r = await self.call("sendMessage", chat_id=cid, text=text, reply_markup=kb,
                            **({"message_thread_id": thread} if thread else {}))
        mid = int(r["message_id"])
        info["control"] = mid
        info["control_rows"] = len(kb["inline_keyboard"])
        self._save(info)
        if pin:
            try:
                await self.hub.tg.call("pinChatMessage", chat_id=cid, message_id=mid, disable_notification=True)
            except TGError as e:
                log.info("pin control: %s", e)
        return mid

    async def ensure_control(self) -> int | None:
        """2.36.0: the pinned banner is always there, with all of its buttons (♊ הראה לי כפילויות): sent and pinned when
        missing, its buttons updated when a version added one."""
        info = self.info()
        if not self.chat_id():
            return None
        if not info.get("control"):
            return await self.control_message(pin=True)
        if int(info.get("control_rows") or 0) != len(self.control_rows()):
            mid = await self.control_message()
            info = self.info()
            info["control_rows"] = len(self.control_rows())
            self._save(info)
            return mid
        return int(info["control"])

    def stats(self) -> dict:
        f = self.db.one("SELECT COUNT(*) c FROM vault_files")["c"]
        lk = self.db.one("SELECT COUNT(*) c FROM link_cache")["c"]
        return {"files": f, "links": lk}

    # ------------------------------------------------------------------ 📣 news
    async def news(self, text: str, key: str | None = None, markup: dict | None = None) -> int | None:
        """A report in 📣. With a key, the same message is edited (progress), and a new key starts a new message.
        2.40.0: markup = buttons under the report (kept on every edit)."""
        cid, thread = self.chat_id(), self.topic("news")
        if not cid or not thread:
            return None
        text = text[:4000]
        mk = {"reply_markup": markup} if markup else {}
        if key and key in self._news_ids:
            try:
                await self.hub.tg.call("editMessageText", chat_id=cid, message_id=self._news_ids[key], text=text, **mk)
                return self._news_ids[key]
            except TGError as e:
                if "not modified" in e.description:
                    return self._news_ids[key]
        try:
            r = await self.call("sendMessage", chat_id=cid, message_thread_id=thread, text=text,
                                disable_notification=True, **mk)
        except TGError as e:
            log.info("vault news: %s", e)
            return None
        mid = int(r["message_id"])
        if key:
            self._news_ids[key] = mid
            if len(self._news_ids) > 200:
                self._news_ids.pop(next(iter(self._news_ids)))
        return mid

    def done_news(self, key: str) -> None:
        self._news_ids.pop(key, None)

    # ------------------------------------------------------------------ files
    def _record(self, topic: str, chat_id: int, msg_id: int, name: str, size: int, ref: str = "") -> None:
        self.db.x("INSERT INTO vault_files(topic,chat_id,msg_id,name,size,ref,added) VALUES(?,?,?,?,?,?,?)",
                  (topic, chat_id, msg_id, name[:300], int(size or 0), ref[:200], time.time()))

    async def put_path(self, path: str, caption: str = "", kind: str = "document", as_video: bool = False,
                       topic: str | None = None, ref: str = "") -> dict | None:
        """Upload a local file into its topic. -> the sent message (Bot API shape) or None when there is no group."""
        cid = self.chat_id()
        if not cid:
            return None
        name = os.path.basename(path)
        topic = topic or route(kind if not as_video else "video", name, caption)
        thread = self.topic(topic)
        if not thread:
            return None
        size = os.path.getsize(path)
        s = self.hub.s
        from .media import mtproto
        await self._pace()
        if size <= 49 * 2**20:
            m = await self._send_small(cid, thread, path, caption, as_video, kind)
        elif mtproto.configured(s.tg_api_id, s.tg_api_hash):
            m = await mtproto.send_big(s.tg_api_id, s.tg_api_hash, s.bot_token, cid, path, caption, as_video, topic=thread)
        else:
            return None
        self._record(topic, cid, int(m["message_id"]), name, size, ref)
        return m

    async def _send_small(self, cid: int, thread: int, path: str, caption: str, as_video: bool, kind: str) -> dict:
        tg = self.hub.tg
        method, field = ("sendVideo", "video") if as_video else ("sendAudio", "audio") if kind == "audio" else ("sendDocument", "document")
        data = {"chat_id": str(cid), "message_thread_id": str(thread), "caption": (caption or "")[:1000],
                "disable_notification": "true"}
        if as_video:
            data["supports_streaming"] = "true"
        with open(path, "rb") as f:
            r = await tg.client.post(tg.base + method, data=data, files={field: (os.path.basename(path), f)}, timeout=900)
        j = r.json()
        if not j.get("ok"):
            raise TGError(method, j.get("description", "unknown"), j.get("error_code", 0))
        return j["result"]

    async def put_bytes(self, name: str, data: bytes, caption: str = "", topic: str | None = None) -> dict | None:
        cid = self.chat_id()
        topic = topic or route("document", name, caption)
        thread = self.topic(topic) if cid else None
        if not cid or not thread:
            return None
        tg = self.hub.tg
        await self._pace()
        r = await tg.client.post(tg.base + "sendDocument", data={"chat_id": str(cid), "message_thread_id": str(thread),
                                                                "caption": (caption or "")[:1000],
                                                                "disable_notification": "true"},
                                 files={"document": (name, data)}, timeout=120 + len(data) // 200_000)
        j = r.json()
        if not j.get("ok"):
            raise TGError("sendDocument", j.get("description", "unknown"), j.get("error_code", 0))
        m = j["result"]
        self._record(topic, cid, int(m["message_id"]), name, len(data))
        return m

    async def copy_in(self, from_chat: int, msg_id: int, topic: str, caption: str | None = None, ref: str = "") -> int | None:
        """A copy of a message the bot can see (a user's chat, a storage channel) into a topic."""
        cid, thread = self.chat_id(), self.topic(topic)
        if not cid or not thread:
            return None
        p = {"chat_id": cid, "from_chat_id": from_chat, "message_id": msg_id, "message_thread_id": thread,
             "disable_notification": True}
        if caption is not None:
            p["caption"] = caption[:1000]
        r = await self.call("copyMessage", **p)
        mid = int(r["message_id"])
        self._record(topic, cid, mid, ref or "", 0, ref)
        return mid

    async def send_to(self, chat: int, chat_id: int, msg_id: int, caption: str | None = None) -> int:
        p = {"chat_id": chat, "from_chat_id": chat_id, "message_id": msg_id}
        if caption is not None:
            p["caption"] = caption[:1000]
        r = await self.hub.tg.call("copyMessage", **p)
        return int(r["message_id"])

    # ------------------------------------------------------------------ previews (🖼)
    async def thumb_put(self, mid: int, data: bytes) -> bool:
        cid, thread = self.chat_id(), self.topic("photos")
        if not cid or not thread:
            return False
        tg = self.hub.tg
        await self._pace()
        try:
            r = await tg.client.post(tg.base + "sendPhoto", data={"chat_id": str(cid), "message_thread_id": str(thread),
                                                                 "caption": f"🖼 #{int(mid)}", "disable_notification": "true"},
                                     files={"photo": (f"{int(mid)}.jpg", data)}, timeout=60)
            j = r.json()
        except Exception as e:  # noqa: BLE001
            log.info("thumb to vault: %s", e)
            return False
        if not j.get("ok"):
            return False
        m = j["result"]
        ph = (m.get("photo") or [{}])[-1]
        if not ph.get("file_id"):
            return False
        self.db.x("INSERT OR REPLACE INTO vault_thumbs(movie_id,file_id,msg_id) VALUES(?,?,?)",
                  (int(mid), ph["file_id"], int(m.get("message_id") or 0)), mark_dirty=False)
        self._thumbs[int(mid)] = data
        return True

    async def thumb_get(self, mid: int) -> bytes | None:
        mid = int(mid)
        if mid in self._thumbs:
            return self._thumbs[mid]
        row = self.db.one("SELECT file_id FROM vault_thumbs WHERE movie_id=?", (mid,))
        if not row:
            return None
        try:
            data = await self.hub.tg.download(row["file_id"])
        except Exception:  # noqa: BLE001 - deleted from the group: it will be read again from the source
            self.db.x("DELETE FROM vault_thumbs WHERE movie_id=?", (mid,), mark_dirty=False)
            return None
        if len(self._thumbs) > 300:
            self._thumbs.pop(next(iter(self._thumbs)))
        self._thumbs[mid] = data
        return data

    # ------------------------------------------------------------------ the link cache
    def cached(self, key: str):
        if not features.on(CACHE_KEY):
            return None
        return self.db.one("SELECT * FROM link_cache WHERE key=?", (key,))

    def remember(self, key: str, chat_id: int, msg_id: int, kind: str, name: str, size: int) -> None:
        if not features.on(CACHE_KEY):
            return
        self.db.x("INSERT INTO link_cache(key,chat_id,msg_id,kind,name,size,added) VALUES(?,?,?,?,?,?,?) "
                  "ON CONFLICT(key) DO UPDATE SET chat_id=excluded.chat_id, msg_id=excluded.msg_id, kind=excluded.kind, "
                  "name=excluded.name, size=excluded.size, added=excluded.added",
                  (key, int(chat_id), int(msg_id), kind, name[:300], int(size or 0), time.time()))

    def forget(self, key: str) -> None:
        self.db.x("DELETE FROM link_cache WHERE key=?", (key,))

    # ------------------------------------------------------------------ callbacks (vt:...)
    async def on_callback(self, uid: int, chat: int, data: str, cb_id: str) -> None:
        p = data.split(":")
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט יכולים ללחוץ כאן.",
                          show_alert=False)
            return
        act = p[1] if len(p) > 1 else ""
        if act in ("yes", "no") and len(p) > 2:
            cid = int(p[2])
            title = self.offers.pop(cid, "") or "קבוצת המחסן"
            if act == "no":
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="בסדר, לא נגעתי בקבוצה.")
                return
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="מכין את הקבוצה…")
            try:
                info = await self.setup(cid, title)
                await tg.send_message(chat, f"✅ קבוצת המחסן מוכנה: «{info.get('title') or title}»\n"
                                            f"נפתחו {len(info.get('topics') or {})} נושאים, והודעת הבקרה הוצמדה ב-📣.")
                await self.news("✅ קבוצת המחסן הוגדרה. מעכשיו קבצים חדשים נשמרים כאן לפי הנושאים.")
            except TGError as e:
                from .errors_he import friendly
                await tg.send_message(chat, "❌ לא הצלחתי להכין את הקבוצה: " + friendly(e.description, "vault") +
                                      "\nבדקו שיש לי הרשאת ניהול נושאים.")
            return
        if act == "refresh":
            from .vault_refresh import refresh_press
            await refresh_press(self.hub, uid, cb_id)
            return
        if act == "dups" or act.startswith("d"):
            dup = getattr(self.hub, "dups", None)
            if dup is not None:
                await dup.on_callback(uid, chat, data, cb_id)
                return
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)
