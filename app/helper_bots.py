"""2.40.4 helper_bots: more bots that the main bot sends through, so the storage groups fill faster.

Telegram lets a bot put about 20 messages a minute into one group, and the limit is counted per bot: every helper bot
that is in the group adds another ~20 a minute there. The helpers run nothing of their own - the main bot uses their
tokens, and for every copy it picks whichever bot (itself included) has room soonest in that group's limit; a bot that
gets a 429 slows down by itself and the others go on.

What they can do: copy files that are already in a group they are in (the storage group, a genre group...) - the mirrors,
the private group, the rebuild of old posts. What stays with the main bot: posts and their edits (Telegram lets only the
sender edit a message), files from its own library (a bot sees only what was sent to it), deleting.

/addhelper <token> (the message with the token is deleted at once; the token is kept encrypted), /helpers: the list, where
each one is missing, and how much each sent today.
"""
from __future__ import annotations

import logging
import time

from . import features
from .security import decrypt, encrypt
from .telegram import TG, TGError

log = logging.getLogger("helpers")

KEY = "helper_bots"
SCHEMA = """
CREATE TABLE IF NOT EXISTS helper_bots(
  bot_id INTEGER PRIMARY KEY, username TEXT NOT NULL DEFAULT '', token TEXT NOT NULL, added REAL NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS helper_sent(day TEXT NOT NULL, bot_id INTEGER NOT NULL, n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(day, bot_id));
"""
MEMBER_TTL = 600
COPY_METHODS = ("copyMessage", "copyMessages")


class HelperBots:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._clients: dict[int, TG] = {}
        self._member: dict[tuple[int, int], tuple[float, bool]] = {}
        self._buckets: dict[int, object] = {}
        self._main_id = 0
        self._rows: tuple[float, list[dict]] | None = None

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ the list
    def rows(self, enabled_only: bool = True) -> list[dict]:
        if enabled_only:                               # asked on every copy: kept for 30 seconds
            hit = self._rows
            if hit is not None and time.monotonic() - hit[0] < 30:
                return hit[1]
        q = "SELECT * FROM helper_bots" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY added"
        out = [dict(r) for r in self.db.q(q)]
        if enabled_only:
            self._rows = (time.monotonic(), out)
        return out

    def ids(self) -> set[int]:
        return {int(r["bot_id"]) for r in self.rows()}

    def client(self, bot_id: int) -> TG | None:
        bot_id = int(bot_id)
        c = self._clients.get(bot_id)
        if c is not None:
            return c
        r = self.db.one("SELECT token FROM helper_bots WHERE bot_id=? AND enabled=1", (bot_id,))
        if not r:
            return None
        try:
            token = decrypt(self.hub.s.secret_key, r["token"])
        except Exception:  # noqa: BLE001
            return None
        c = self._clients[bot_id] = TG(token, self.hub.tg.client)
        return c

    def bucket(self, bot_id: int):
        b = self._buckets.get(bot_id)
        if b is None:
            from .movies.fastpool import TokenBucket
            b = self._buckets[bot_id] = TokenBucket(30.0, burst=30)
        return b

    async def add(self, token: str) -> dict:
        token = token.strip()
        if ":" not in token or len(token) < 30:
            raise ValueError("זה לא נראה כמו טוקן של בוט (מספר:אותיות, מ-BotFather).")
        c = TG(token, self.hub.tg.client)
        try:
            me = await c.call("getMe")
        except TGError as e:
            raise ValueError(f"טלגרם לא מכירה את הטוקן הזה ({e.description[:60]}).") from e
        bot_id = int(me.get("id") or 0)
        if not me.get("is_bot") or not bot_id:
            raise ValueError("הטוקן לא שייך לבוט.")
        if bot_id == await self.main_id():
            raise ValueError("זה הטוקן של הבוט הראשי עצמו.")
        self.db.x("INSERT OR REPLACE INTO helper_bots(bot_id,username,token,added,enabled) VALUES(?,?,?,?,1)",
                  (bot_id, me.get("username") or "", encrypt(self.hub.s.secret_key, token), time.time()))
        self._clients[bot_id] = c
        self._rows = None
        return {"bot_id": bot_id, "username": me.get("username") or ""}

    def remove(self, bot_id: int) -> None:
        self.db.x("DELETE FROM helper_bots WHERE bot_id=?", (int(bot_id),))
        self._clients.pop(int(bot_id), None)
        self._rows = None

    async def main_id(self) -> int:
        if not self._main_id:
            try:
                me = await self.hub.tg.call("getMe")
                self._main_id = int((me or {}).get("id") or 0)
            except Exception:  # noqa: BLE001
                self._main_id = 0
        return self._main_id

    # ------------------------------------------------------------------ where each one may send
    async def in_chat(self, bot_id: int, chat: int, post: bool = True) -> bool:
        """Is this helper in the chat, allowed to send there (a channel: an admin that may post)? Asked by the main
        bot, kept for 10 minutes."""
        k = (int(bot_id), int(chat))
        hit = self._member.get(k)
        if hit and time.monotonic() - hit[0] < MEMBER_TTL:
            return hit[1]
        ok = False
        try:
            m = await self.hub.tg.call("getChatMember", chat_id=chat, user_id=bot_id)
            m = m if isinstance(m, dict) else {}
            st = m.get("status")
            if st == "administrator":
                ok = m.get("can_post_messages", True) is not False
            elif st == "member":
                ok = True
            elif st == "restricted":
                ok = bool(m.get("is_member")) and m.get("can_send_messages", True) is not False
        except TGError:
            ok = False
        self._member[k] = (time.monotonic(), ok)
        return ok

    def forget(self, bot_id: int, chat: int) -> None:
        """A helper failed in a chat (kicked, no rights): it is left out there for 10 minutes."""
        self._member[(int(bot_id), int(chat))] = (time.monotonic(), False)

    async def members_in(self, chat: int) -> int:
        n = 0
        for r in self.rows():
            if await self.in_chat(r["bot_id"], chat):
                n += 1
        return n

    async def candidates(self, chat: int, from_chat) -> list[int]:
        """Helpers that may copy into chat from from_chat (they must be in both; a private chat is never theirs)."""
        if not self.on():
            return []
        try:
            src = int(from_chat or 0)
        except (TypeError, ValueError):
            return []
        if src >= 0:                                   # the main bot's library (a private chat): only the main bot sees it
            return []
        out = []
        for r in self.rows():
            b = int(r["bot_id"])
            if await self.in_chat(b, chat) and (src == chat or await self.in_chat(b, src)):
                out.append(b)
        return out

    # ------------------------------------------------------------------ how much each one sent
    def count(self, bot_id: int, n: int = 1) -> None:
        self.db.x("INSERT INTO helper_sent(day,bot_id,n) VALUES(?,?,?) ON CONFLICT(day,bot_id) DO UPDATE SET n=n+?",
                  (features.today(), int(bot_id), int(n), int(n)), mark_dirty=False)

    def today(self) -> dict[int, int]:
        return {int(r["bot_id"]): int(r["n"]) for r in self.db.q("SELECT bot_id, n FROM helper_sent WHERE day=?", (features.today(),))}

    def stats_line(self) -> str:
        rows = self.rows()
        if not rows or not self.on():
            return ""
        t = self.today()
        parts = [f"ראשי {t.get(0, 0):,}"] + [f"@{r['username'] or r['bot_id']} {t.get(int(r['bot_id']), 0):,}" for r in rows]
        return f"🤖 {len(rows)} בוטים עוזרים · היום: " + " · ".join(parts)

    # ------------------------------------------------------------------ /helpers and /addhelper
    async def screen(self) -> tuple[str, dict]:
        rows = self.rows(enabled_only=False)
        posts = getattr(self.hub, "vault_posts", None)
        targets = [t for t in posts.targets()] if posts is not None else []
        dd = getattr(self.hub, "dedupe", None)
        t_today = self.today()
        lines = ["🤖 <b>בוטים עוזרים</b>",
                 "כל בוט עוזר שהוא מנהל בקבוצה מוסיף עוד כ-20 הודעות בדקה לאותה קבוצה. הבוט הראשי מחלק ביניהם את העבודה."]
        kb = []
        if not rows:
            lines.append("\nעוד אין בוטים עוזרים.")
        for r in rows:
            missing = []
            for t in targets:
                if not await self.in_chat(r["bot_id"], t["chat_id"]):
                    missing.append(dd.target_name(t) if dd is not None else str(t["chat_id"]))
            state = "✅ בכל המחסנים" if not missing else "⚠️ חסר ב: " + ", ".join(missing)
            lines.append(f"\n@{r['username'] or r['bot_id']} · {state} · היום {t_today.get(int(r['bot_id']), 0):,} הודעות")
            kb.append([{"text": f"🗑 להסיר את @{r['username'] or r['bot_id']}", "callback_data": f"hb:rm:{r['bot_id']}"}])
        lines.append("\nלהוספה: פותחים בוט חדש ב-@BotFather, שולחים כאן ‎/addhelper ואחריו הטוקן שלו, ומוסיפים אותו כמנהל "
                     "בקבוצת המחסן, בקבוצות הז'אנרים ובקבוצה הפרטית.")
        if rows:
            kb.append([{"text": "🔄 בדיקה מחדש", "callback_data": "hb:chk"}])
        return "\n".join(lines), {"inline_keyboard": kb}

    async def show(self, chat: int, edit: int | None = None) -> None:
        text, kb = await self.screen()
        if edit:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=edit, text=text, parse_mode="HTML", reply_markup=kb)
                return
            except TGError:
                pass
        await self.hub.tg.send_message(chat, text, parse_mode="HTML", reply_markup=kb)

    async def command(self, uid: int, chat: int, msg_id: int, rest: str) -> None:
        tg = self.hub.tg
        try:                                           # the token never stays in the chat
            await tg.call("deleteMessage", chat_id=chat, message_id=msg_id)
        except TGError:
            pass
        if not rest.strip():
            await tg.send_message(chat, "שימוש: ‎/addhelper ואחריו הטוקן מ-BotFather.")
            return
        try:
            r = await self.add(rest)
        except ValueError as e:
            await tg.send_message(chat, f"❌ {e}")
            return
        await tg.send_message(chat, f"✅ @{r['username']} נוסף כבוט עוזר. עכשיו צריך להוסיף אותו כמנהל בקבוצת המחסן, בקבוצות "
                                    "הז'אנרים ובקבוצה הפרטית. ב-‎/helpers רואים איפה הוא עוד חסר.")

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט.")
            return
        p = data.split(":")
        if len(p) > 2 and p[1] == "rm" and p[2].isdigit():
            self.remove(int(p[2]))
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הוסר")
        elif len(p) > 1 and p[1] == "chk":
            self._member.clear()
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="נבדק מחדש")
        else:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
        await self.show(chat, edit=msg_id)
