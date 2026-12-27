"""2.50.0 storage_anon: the accounts and the bots post into the storage anonymously (the group's name shows, not who).

* "🕶 אנונימיים במחסן" (/crew): the personal account - the storage's owner, or an admin who may add admins - turns on
  Telegram's "Remain anonymous" for itself, the scan account, the main bot and every helper bot, in every storage
  group (a channel already shows only its own name: skipped). Every other right each one has stays as it was; an
  account that is only a member becomes an admin with the smallest right there is ("other") plus anonymous.
  "👤 לבטל אנונימיות" turns it off the same way. What could not be changed is listed (with Telegram's reason).
* While it is on, a check every 6 hours puts back anyone who lost it (a new helper bot, the scan account joining).
* Who sent each message: an anonymous message shows the group as its sender, so the bot keeps a note of who sent it
  (vp_sender: "bot", "me" for the personal account, "scan") - the caption fixers use it, because only the one who sent a
  message can edit it. Older messages keep their real sender, as Telegram keeps it.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger("hub.anon")

SCHEMA = """
CREATE TABLE IF NOT EXISTS vp_sender(
  chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, who TEXT NOT NULL, PRIMARY KEY(chat_id, msg_id)
) WITHOUT ROWID;
"""
EVERY = 6 * 3600


class StorageAnon:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.sleep = asyncio.sleep
        self.busy = False
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()

    def on(self) -> bool:
        return self.db.meta_get("anon:on", "") == "1"

    # ------------------------------------------------------------------ who sent it
    def record(self, chat: int, msg_id: int, who: str) -> None:
        if not msg_id or not self.on():
            return
        self.db.x("INSERT OR REPLACE INTO vp_sender(chat_id,msg_id,who) VALUES(?,?,?)", (int(chat), int(msg_id), who),
                  mark_dirty=False)

    def who(self, chat: int, msg_id: int) -> str:
        r = self.db.one("SELECT who FROM vp_sender WHERE chat_id=? AND msg_id=?", (int(chat), int(msg_id)))
        return r["who"] if r else ""

    # ------------------------------------------------------------------ Telegram's requests
    @staticmethod
    def _participant_request(channel, user):
        from telethon.tl.functions.channels import GetParticipantRequest
        return GetParticipantRequest(channel, user)

    @staticmethod
    def _rights(old, anonymous: bool):
        """The same rights, only "anonymous" changed (a member: the smallest admin right, "other")."""
        from telethon.tl.types import ChatAdminRights
        if old is None:
            return ChatAdminRights(other=True, anonymous=anonymous)
        d = {k: v for k, v in old.to_dict().items() if k != "_"}
        d["anonymous"] = anonymous
        if not any(v for k, v in d.items() if k != "anonymous"):
            d["other"] = True                                 # an admin with no right at all is not an admin
        return ChatAdminRights(**d)

    @staticmethod
    def _edit_request(channel, user, rights, rank: str):
        from telethon.tl.functions.channels import EditAdminRequest
        return EditAdminRequest(channel=channel, user_id=user, admin_rights=rights, rank=rank or "")

    async def _set_one(self, c, channel, user, want: bool) -> str:
        """-> "changed" | "same" """
        got = await c(self._participant_request(channel, user))
        part = getattr(got, "participant", None)
        old = getattr(part, "admin_rights", None)
        if old is not None and bool(getattr(old, "anonymous", False)) == want:
            return "same"
        if old is None and not want:
            return "same"                                     # a member is not anonymous anyway
        await c(self._edit_request(channel, user, self._rights(old, want), getattr(part, "rank", "") or ""))
        return "changed"

    async def _who_all(self, c) -> list[tuple[str, object]]:
        """(label, the user as the personal account sees it): itself, the scan account, the main bot, the helpers."""
        out: list[tuple[str, object]] = [("החשבון האישי", "me")]
        su = getattr(getattr(self.hub, "g2", None), "scan_user", None)
        if su is not None and su.configured():
            try:
                me = await (await su.client()).get_me()
                out.append(("חשבון הסריקה", await c.get_input_entity(me.username or int(me.id))))
            except Exception as e:  # noqa: BLE001
                log.info("anon: scan account: %s", e)
        try:
            bot = await self.hub.tg.call("getMe")
            out.append(("הבוט", await c.get_input_entity(bot.get("username") or int(bot.get("id") or 0))))
        except Exception as e:  # noqa: BLE001
            log.info("anon: the bot: %s", e)
        hb = getattr(self.hub, "helpers", None)
        for r in (hb.rows() if hb is not None else []):
            try:
                out.append((f"@{r['username'] or r['bot_id']}", await c.get_input_entity(r["username"] or int(r["bot_id"]))))
            except Exception as e:  # noqa: BLE001
                log.info("anon: helper %s: %s", r.get("username"), e)
        return out

    async def apply(self, want: bool = True, say=None) -> dict:
        """Everyone anonymous (or not) in every storage group. -> {"changed", "same", "failed": [text], "groups"}"""
        if self.busy:
            raise RuntimeError("כבר מעדכן. חכה שיסתיים.")
        tgu = self.hub.tguser
        if not tgu.configured():
            raise RuntimeError("צריך חשבון אישי מחובר (‎/login), כי רק בעלים או מנהל במחסן יכול לשנות הרשאות.")
        self.busy = True
        res = {"changed": 0, "same": 0, "failed": [], "groups": 0}
        try:
            c = await tgu.client()
            people = await self._who_all(c)
            posts = getattr(self.hub, "vault_posts", None)
            targets = posts.targets() if posts is not None else []
            for i, t in enumerate(targets):
                if say is not None:
                    await say(f"🕶 מעדכן את {t.get('title') or t.get('key')}… {int(i * 100 / max(1, len(targets)))}%")
                try:
                    ent = await c.get_entity(await tgu.peer(int(t["chat_id"])))
                except Exception as e:  # noqa: BLE001
                    res["failed"].append(f"{t.get('title') or t.get('key')}: {e}")
                    continue
                if getattr(ent, "broadcast", False):
                    continue                                  # a channel: only its name shows anyway
                res["groups"] += 1
                for label, user in people:
                    try:
                        r = await self._set_one(c, ent, user, want)
                        res[r] += 1
                    except Exception as e:  # noqa: BLE001
                        res["failed"].append(f"{label} ב{t.get('title') or t.get('key')}: {type(e).__name__}")
                    await self.sleep(1.0)
            self.db.meta_set("anon:on", "1" if want else "")
        finally:
            self.busy = False
        return res

    async def loop(self) -> None:
        await asyncio.sleep(900)
        while True:
            try:
                if self.on() and self.hub.tguser.configured():
                    await self.apply(True)                    # a new helper / the scan account: anonymous too
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("anon refresh: %s", e)
            await asyncio.sleep(EVERY)

    @staticmethod
    def report(res: dict, want: bool) -> str:
        head = ("🕶 מעכשיו הקבצים במחסן נשלחים בשם הקבוצה, בלי שם של חשבון או בוט." if want
                else "👤 האנונימיות בוטלה: ההודעות החדשות יופיעו שוב בשם מי ששלח.")
        lines = [head, f"שונה: {res['changed']} · כבר היה כך: {res['same']} · קבוצות: {res['groups']}",
                 "הודעות ישנות נשארות בשם מי ששלח אותן: כך טלגרם שומרת אותן."]
        if res["failed"]:
            lines += ["", "⚠️ לא הצלחתי לשנות:"] + [f"• {x}" for x in res["failed"][:8]]
            lines.append("בדרך כלל זה כי לחשבון האישי אין במחסן הרשאה להוסיף מנהלים.")
        return "\n".join(lines)
