"""Wave 7 C in the bot (admins): /todo /user /quick /jobs /findid /preview, and the am: buttons."""
from __future__ import annotations

import html
from datetime import datetime

from . import features

ON = features.on


def _d(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m %H:%M") if ts else "—"


class AdminMoreBot:
    def __init__(self, bot):
        self.bot = bot
        self.hub = bot.hub

    async def send(self, chat: int, text: str, markup: dict | None = None):
        return await self.bot._send(chat, text, **({"reply_markup": markup} if markup else {}))

    async def command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        if not self.hub.is_admin(uid):
            return False
        m = self.hub.more
        if cmd == "/todo" and ON("admin_todo_queue"):
            items = m.todo(15)
            if not items:
                await self.send(chat, "📝 אין כלום שממתין לבדיקה 🎉")
                return True
            rows = [[{"text": f"✓ {x['label']}: {x['title'][:28]}", "callback_data": f"am:done:{x['kind']}:{x['ref']}"}] for x in items[:10]]
            lines = [f"{x['label']} · {html.escape(x['title'][:60])}" + (f" ({html.escape(x['sub'][:30])})" if x["sub"] else "") for x in items]
            await self.send(chat, f"📝 ממתין לבדיקה ({len(m.todo(500))}):\n" + "\n".join(lines) + "\n\nלחיצה מסמנת כטופל:", {"inline_keyboard": rows})
            return True
        if cmd in ("/user", "/finduser") and ON("admin_user_lookup"):
            q = rest.strip()
            if not q:
                await self.send(chat, "שימוש: /user שם, @שם_משתמש, מספר או #תגית")
                return True
            us = self.hub.admin.users(q, 8)
            if not us:
                await self.send(chat, "לא נמצא משתמש.")
                return True
            if len(us) > 1:
                rows = [[{"text": f"{u['name'][:30]} · {u['id']}", "callback_data": f"am:user:{u['id']}"}] for u in us]
                await self.send(chat, f"🔎 {len(us)} משתמשים:", {"inline_keyboard": rows})
                return True
            await self.card(chat, us[0]["id"])
            return True
        if cmd == "/quick" and ON("admin_quick_actions"):
            from .admin_more import QUICK
            rows = [[{"text": v, "callback_data": f"am:q:{k}"}] for k, v in QUICK.items()]
            await self.send(chat, "⚡ פעולות מהירות:", {"inline_keyboard": rows})
            return True
        if cmd == "/alljobs" and ON("jobs_board"):
            js = [j for j in m.jobs() if j["status"] in ("queued", "running")]
            if not js:
                await self.send(chat, "⚙️ אין משימות שרצות עכשיו.")
                return True
            rows = [[{"text": f"⏹ עצירה: {j['name']} {j['label'][:20]}", "callback_data": f"am:stop:{j['id']}"}] for j in js[:10]]
            lines = [f"• {j['name']} · {html.escape(j['label'][:40])} · {html.escape(j['detail'][:60])} ({j['user']})" for j in js]
            await self.send(chat, "⚙️ משימות רצות:\n" + "\n".join(lines), {"inline_keyboard": rows})
            return True
        if cmd == "/findid" and ON("admin_id_search"):
            try:
                r = m.id_search(rest.strip())
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}\nשימוש: /findid file_id / message_id / מספר")
                return True
            if not r:
                await self.send(chat, "לא נמצא כלום.")
                return True
            names = {"users": "👤 משתמשים", "movies": "🎬 כותרים", "sources": "📁 קבצי כותרים", "songs": "🎵 שירים", "files": "📄 קבצים", "groups": "👥 קבוצות"}
            out = []
            for k, rows in r.items():
                out.append(names.get(k, k))
                for x in rows[:8]:
                    out.append("  • " + html.escape(" · ".join(str(v) for v in x.values() if v not in (None, ""))[:120]))
            await self.send(chat, "\n".join(out))
            return True
        if cmd == "/preview" and ON("broadcast_preview"):
            try:
                await m.preview(uid, rest)
            except ValueError:
                await self.send(chat, "שימוש: /preview הטקסט של ההודעה")
            return True
        return False

    async def card(self, chat: int, uid: int) -> None:
        try:
            u = self.hub.admin.user_card(uid)
        except ValueError as e:
            await self.send(chat, f"⚠️ {e}")
            return
        lines = [f"👤 <b>{html.escape(u['name'])}</b> ({uid})" + (f" @{u['username']}" if u["username"] else ""),
                 f"הצטרף {_d(u['first_seen'])} · נראה {_d(u['last_seen'])} · {u['days']} ימים",
                 f"🎬 {u['titles']} · 🎵 {u['plays']} · 🧠 {u['chats']} (${u['ai_cost']})"]
        if u.get("blocked"):
            lines.append("⛔ חסום")
        if u.get("inactive"):
            lines.append("🚫 חסם את הבוט")
        if u.get("tags"):
            lines.append("🏷️ " + " ".join("#" + t for t in u["tags"]))
        if u.get("note") and ON("admin_user_notes"):
            lines.append("📝 " + html.escape(u["note"][:300]))
        h = u.get("history") or {}
        if h.get("source"):
            lines.append("מקור: " + h["source"])
        if h.get("titles"):
            lines.append("אחרונים: " + ", ".join(html.escape(t["title"][:24]) for t in h["titles"][:5]))
        rows = []
        if ON("user_block"):
            rows.append([{"text": "✅ ביטול חסימה" if u.get("blocked") else "⛔ חסימה", "callback_data": f"am:blk:{uid}:{0 if u.get('blocked') else 1}"}])
        await self.send(chat, "\n".join(lines), {"inline_keyboard": rows} if rows else None)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str) -> bool:
        if not data.startswith("am:"):
            return False
        if not self.hub.is_admin(uid):
            return True
        p = data.split(":")
        m, toast = self.hub.more, ""
        try:
            if p[1] == "done" and len(p) >= 4:
                m.todo_done(p[2], ":".join(p[3:]))
                toast = "✅ סומן כטופל"
            elif p[1] == "user" and p[2].lstrip("-").isdigit():
                await self.card(chat, int(p[2]))
            elif p[1] == "q" and len(p) > 2:
                toast = await m.quick(p[2], uid, self.bot)
            elif p[1] == "stop" and p[2].isdigit():
                toast = "⏹ נעצרה" if m.cancel_job(int(p[2])) else "כבר הסתיימה"
            elif p[1] == "blk" and len(p) > 3:
                self.hub.admin.block(int(p[2]), p[3] == "1")
                toast = "⛔ נחסם" if p[3] == "1" else "✅ החסימה בוטלה"
        except Exception as e:  # noqa: BLE001
            toast = f"⚠️ {e}"
        try:
            await self.hub.tg.call("answerCallbackQuery", callback_query_id=cb_id, text=str(toast)[:180])
        except Exception:  # noqa: BLE001
            pass
        return True


def register_entries() -> None:
    from .registry.surfaces import cmd, register_feature
    register_feature("admin_todo_queue", bot=[cmd("todo", "📝 ממתין לבדיקה", roles="admin", order=99)])
    register_feature("admin_user_lookup", bot=[cmd("user", "👤 חיפוש משתמש", roles="admin", order=100)])
    register_feature("admin_quick_actions", bot=[cmd("quick", "⚡ פעולות מהירות", roles="admin", order=101)])
    register_feature("jobs_board", bot=[cmd("alljobs", "⚙️ כל המשימות שרצות", roles="admin", order=102)])
    register_feature("admin_id_search", bot=[cmd("findid", "🔢 חיפוש לפי מזהה", roles="admin", order=103)])
    register_feature("broadcast_preview", bot=[cmd("preview", "👁 תצוגה מקדימה להודעה", roles="admin", order=104)])
    register_feature("docs_in_bot", bot=[cmd("docs", "📚 המדריכים", order=105)])
    register_feature("plugin_examples", bot=[cmd("examples", "🧩 תוספים לדוגמה", roles="admin", order=106)])
    register_feature("data_export_user", bot=[cmd("mydata", "📦 כל המידע שלי", order=107)])
    register_feature("terms_privacy_pages", bot=[cmd("terms", "📜 תנאי שימוש ופרטיות", order=108)])
