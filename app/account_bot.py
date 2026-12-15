"""Wave 6 D in the bot: /notifs /snooze /support /faq /whoami /linkcode, admin /schedule /plan, the nt: buttons."""
from __future__ import annotations

from datetime import datetime

from . import features
from .version import APP_VERSION

ON = features.on


class AccountBot:
    def __init__(self, bot):
        self.bot = bot
        self.hub = bot.hub

    async def send(self, chat: int, text: str, markup: dict | None = None):
        return await self.bot._send(chat, text, **({"reply_markup": markup} if markup else {}))

    async def command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        n, a = self.hub.notifs, self.hub.account
        if cmd == "/start" and ON("sync_tg_profile"):
            try:
                await a.sync_photo(uid)                  # the name is synced on every message; the photo once a day
            except Exception:  # noqa: BLE001
                pass
            return False
        if cmd == "/notifs" and ON("notif_center"):
            items = n.items(uid, 10)
            n.mark_read(uid)
            if not items:
                await self.send(chat, "🔔 אין התראות.")
                return True
            lines = [f"{'🔵' if not x['read'] else '▫️'} {datetime.fromtimestamp(x['ts']).strftime('%d/%m %H:%M')} · {x['text'].splitlines()[0][:80]}" for x in items]
            await self.send(chat, "🔔 ההתראות האחרונות:\n" + "\n".join(lines))
            return True
        if cmd == "/snooze" and ON("snooze_notifs"):
            hours = {"1h": 1, "1d": 24, "1w": 168, "שעה": 1, "יום": 24, "שבוע": 168, "off": 0, "0": 0}.get(rest.strip().lower(), None)
            if hours is None:
                await self.send(chat, "🔕 להשתיק את ההודעות היזומות:", {"inline_keyboard": [[
                    {"text": "שעה", "callback_data": "nt:snz:1"}, {"text": "יום", "callback_data": "nt:snz:24"},
                    {"text": "שבוע", "callback_data": "nt:snz:168"}, {"text": "ביטול", "callback_data": "nt:snz:0"}]]})
                return True
            n.snooze(uid, hours)
            await self.send(chat, a.he(uid, "🔔 ההשתקה בוטלה." if not hours else f"🔕 לא {{תקבל|תקבלי}} הודעות יזומות ל{rest}. ההתראות נשמרות ב-/notifs."))
            return True
        if cmd == "/support" and ON("support_ticket"):
            if not rest.strip():
                self.bot.pending[uid] = "nt_support"
                await self.send(chat, "🎫 במה אפשר לעזור? כתבו בהודעה אחת, והיא תגיע למנהל.")
                return True
            await self.open(uid, chat, rest)
            return True
        if cmd == "/faq" and ON("faq_section"):
            fs = n.faq()
            await self.send(chat, "❓ שאלות נפוצות:\n\n" + "\n\n".join(f"• {f['q']}\n{f['a']}" for f in fs[:15]) if fs else "עוד אין שאלות נפוצות.")
            return True
        if cmd == "/whoami" and ON("whoami_card"):
            w = a.whoami(uid, "bot", APP_VERSION)
            await self.send(chat, f"🪪 {w['name']}\nמזהה: {uid}\nהצטרפות: {datetime.fromtimestamp(w['since']).strftime('%d/%m/%Y')}\n"
                                  f"גרסה: {APP_VERSION}\nסוג חשבון: {w['membership']}")
            return True
        if cmd == "/linkcode" and ON("link_devices"):
            c = a.link_code(uid)
            await self.send(chat, f"🔑 הקוד לחיבור מכשיר חדש: {c['code']}\nבתוקף 5 דקות, לשימוש אחד. במכשיר החדש בוחרים \"יש לי קוד\".")
            return True
        if cmd == "/schedule" and self.hub.is_admin(uid) and ON("bot_scheduled_msgs"):
            if not rest:
                items = [s for s in n.scheduled() if not s["sent"]]
                await self.send(chat, ("⏰ מתוזמנות:\n" + "\n".join(f"#{s['id']} {datetime.fromtimestamp(s['at']).strftime('%d/%m %H:%M')} → {s['target']}: {s['text'][:50]}" for s in items)
                                       if items else "אין הודעות מתוזמנות.") + "\n\nחדשה: /schedule 2026-12-20 09:30 | הטקסט\nאו: /schedule +2h | הטקסט · ליחיד: /schedule +1h | 12345 | הטקסט")
                return True
            from .notifs import parse_when
            parts = [p.strip() for p in rest.split("|")]
            try:
                if len(parts) < 2:
                    raise ValueError("חסר | בין הזמן לטקסט")
                target, text = ("all", parts[1]) if len(parts) == 2 else (parts[1], "|".join(parts[2:]))
                sid = n.schedule(text, parse_when(parts[0]), target, uid)
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}")
                return True
            await self.send(chat, f"⏰ נקבע (#{sid}).")
            return True
        if cmd == "/findgroup" and self.hub.is_admin(uid) and ON("group_search_name"):        # wave 7 A
            try:
                gl = await self.hub.tguser.list_groups(300)
            except Exception as e:  # noqa: BLE001
                await self.send(chat, f"⚠️ {e}")
                return True
            q = rest.strip().lower()
            hits = [g for g in gl if not q or q in (g["title"] or "").lower() or q in str(g["id"])][:20]
            rows = [[{"text": ("📣 " if g["channel"] else "👥 ") + (g["title"][:34] or str(g["id"])), "callback_data": f"ad:gsync:{g['id']}"}] for g in hits]
            await self.send(chat, f"🔎 {len(hits)} קבוצות" + (f" עם \"{rest.strip()}\"" if q else "") + ". לחיצה מתחילה סריקה:" if hits else "לא נמצאו קבוצות.",
                            {"inline_keyboard": rows} if rows else None)
            return True
        if cmd == "/dryscan" and self.hub.is_admin(uid) and ON("scan_dry_run"):
            if not rest.strip():
                await self.send(chat, "שימוש: /dryscan מזהה_או_קישור_לקבוצה")
                return True
            try:
                r = await self.hub.groups.dry_run(rest.strip())
                await self.send(chat, f"🧪 {r['title']}: {r['messages']:,} הודעות חדשות, מתוכן {r['videos']:,} סרטונים. לא נכתב כלום.")
            except Exception as e:  # noqa: BLE001
                await self.send(chat, f"⚠️ {e}")
            return True
        if cmd == "/plan" and self.hub.is_admin(uid) and ON("membership_status"):
            p = rest.split()
            if len(p) < 2 or not p[0].isdigit():
                await self.send(chat, "שימוש: /plan מספר_משתמש שם_התוכנית [ימים]   (רגיל = ביטול)")
                return True
            name = "" if p[1] == "רגיל" else p[1]
            m = a.set_plan(int(p[0]), name, int(p[2]) if len(p) > 2 and p[2].isdigit() else 0)
            await self.send(chat, f"✅ {p[0]}: {m['plan']}" + (f" עד {datetime.fromtimestamp(m['until']).strftime('%d/%m/%Y')}" if m["until"] else ""))
            return True
        return False

    async def open(self, uid: int, chat: int, text: str, kind: str = "support") -> None:
        try:
            r = await self.hub.notifs.open_ticket(uid, text, kind)
        except ValueError as e:
            await self.send(chat, f"⚠️ {e}")
            return
        msg = f"🎫 הפנייה נפתחה (#{r['id']}). המנהל יענה כאן."
        if r.get("auto"):
            msg += f"\n\n💡 אולי זה עוזר: {r['auto']['q']}\n{r['auto']['a']}"
        await self.send(chat, msg)

    async def pending(self, uid: int, chat: int, kind: str, text: str) -> bool:
        n = self.hub.notifs
        if kind == "nt_support":
            await self.open(uid, chat, text)
            return True
        if kind.startswith("nt_reply:") and self.hub.is_admin(uid):
            try:
                await n.reply(int(kind.split(":")[1]), text, True)
                await self.send(chat, "✅ התשובה נשלחה.")
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}")
            return True
        if kind.startswith("nt_ureply:"):
            try:
                await n.reply(int(kind.split(":")[1]), text, False, uid)
                await self.send(chat, "✅ נשלח למנהל.")
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}")
            return True
        return False

    async def callback(self, uid: int, chat: int, data: str, cb_id: str) -> bool:
        if not data.startswith("nt:"):
            return False
        _, act, arg = (data.split(":", 2) + ["", ""])[:3]
        n, toast = self.hub.notifs, ""
        if act == "later" and arg.isdigit():
            toast = "⏰ אזכיר בעוד 3 שעות" if n.later(uid, int(arg)) else "לא נמצא"
        elif act == "snz" and arg.isdigit():
            n.snooze(uid, int(arg))
            toast = "🔕 הושתק" if int(arg) else "🔔 ההשתקה בוטלה"
        elif act == "reply" and arg.isdigit() and self.hub.is_admin(uid):
            self.bot.pending[uid] = f"nt_reply:{arg}"
            await self.send(chat, f"↩️ כתבו את התשובה לפנייה #{arg}:")
        elif act == "ureply" and arg.isdigit():
            self.bot.pending[uid] = f"nt_ureply:{arg}"
            await self.send(chat, f"↩️ כתבו את ההודעה לפנייה #{arg}:")
        elif act == "close" and arg.isdigit() and self.hub.is_admin(uid):
            n.close(int(arg))
            toast = "✅ נסגר"
        try:
            await self.hub.tg.call("answerCallbackQuery", callback_query_id=cb_id, text=toast[:180])
        except Exception:  # noqa: BLE001
            pass
        return True


def register_entries() -> None:
    from .registry.surfaces import cmd, register_feature
    register_feature("notif_center", bot=[cmd("notifs", "🔔 ההתראות שלי", order=88)])
    register_feature("snooze_notifs", bot=[cmd("snooze", "🔕 השתקת הודעות", order=89)])
    register_feature("support_ticket", bot=[cmd("support", "🎫 פנייה למנהל", order=91)])
    register_feature("faq_section", bot=[cmd("faq", "❓ שאלות נפוצות", order=92)])
    register_feature("whoami_card", bot=[cmd("whoami", "🪪 הפרטים שלי", order=93)])
    register_feature("link_devices", bot=[cmd("linkcode", "🔑 קוד לחיבור מכשיר", order=94)])
    register_feature("bot_scheduled_msgs", bot=[cmd("schedule", "⏰ הודעה מתוזמנת", roles="admin", order=95)])
    register_feature("membership_status", bot=[cmd("plan", "💳 סוג חשבון למשתמש", roles="admin", order=96)])
    register_feature("group_search_name", bot=[cmd("findgroup", "🔎 חיפוש קבוצה לסריקה", roles="admin", order=97)])
    register_feature("scan_dry_run", bot=[cmd("dryscan", "🧪 ספירה בלי סריקה", roles="admin", order=98)])

