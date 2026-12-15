"""/my - "ההתאמה שלי" in the bot (core_user_personalization_ui, surface: bot).

Shows only what the admin opened: ideas that are on and at level 👁 / 🎛. Every change is checked on the server
(policy.set_pref): a locked or switched-off idea is refused. Callback data: `my:<action>[:<arg>]`."""
from .registry import Locked, RegistryError

PAGE = 8


def _b(text, data):
    return {"text": text, "callback_data": data}


class MyUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot

    async def screen(self, uid: int, chat: int, page: int = 0, note: str = "", extra=None) -> None:
        pol = self.hub.core.policy
        ucx = self.hub.core.ucx
        if not pol.open_for("bot"):
            return await self.bot._send(chat, "🎛 ההתאמה האישית כבויה כרגע.\nהמנהל עוד לא פתח אותה בבוט.")
        items = pol.items_for(uid, "bot")
        can_ask = ucx.requestable(uid, "bot")
        if not items:
            rows = [[_b("🙋 בקשת שליטה בתכונה", "my:rq:0")]] if can_ask else []
            return await self.bot._send(chat, (note + "\n\n" if note else "") + "🎛 ההתאמה שלי\nאין כרגע תכונות שאפשר להתאים בבוט.",
                                        **({"reply_markup": {"inline_keyboard": (extra or []) + rows}} if rows or extra else {}))
        n = max(0, min(page, (len(items) - 1) // PAGE))
        part = items[n * PAGE:(n + 1) * PAGE]
        rows = [[_b(("🙈 " if i["hidden"] else "✅ ") + (i["label"] or i["name"])[:50], f"my:t:{i['key']}")] for i in part]
        nav = []
        if n > 0:
            nav.append(_b("◀️", f"my:p:{n - 1}"))
        if (n + 1) * PAGE < len(items):
            nav.append(_b("▶️", f"my:p:{n + 1}"))
        if nav:
            rows.append(nav)
        if can_ask:
            rows.append([_b("🙋 בקשת שליטה בתכונה נעולה", "my:rq:0")])
        rows.append([_b("↩️ אפס להגדרות המנהל", "my:reset")])
        rows = (extra or []) + rows
        hidden = sum(1 for i in items if i["hidden"])
        text = (f"🎛 ההתאמה שלי\n{len(items)} תכונות שאפשר להסתיר לעצמך" + (f" · {hidden} מוסתרות" if hidden else "")
                + ".\nלחיצה מסתירה או מחזירה. השינוי רק אצלך.")
        await self.bot._send(chat, (note + "\n\n" if note else "") + text, reply_markup={"inline_keyboard": rows})

    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        _, action, arg = (data.split(":", 2) + ["", ""])[:3]
        pol = self.hub.core.policy
        if action == "p":
            await self.screen(uid, chat, int(arg) if arg.isdigit() else 0)
            return ""
        ucx = self.hub.core.ucx
        if action == "reset":
            if self.hub.core.reg.is_on("adv_uc_user_reset"):        # ask first
                await self.bot._send(chat, "↩️ לחזור להגדרות המנהל?\nההסתרות והסידור שלך יימחקו (אפשר לבטל ב-10 השניות הבאות).",
                                     reply_markup={"inline_keyboard": [[_b("כן, לאפס", "my:resetok"), _b("לא", "my:p:0")]]})
                return ""
            n = pol.reset(uid)
            await self.screen(uid, chat, 0, f"↩️ חזרת להגדרות המנהל ({n} שינויים נמחקו).")
            return "אופס"
        if action == "resetok":
            r = ucx.reset_with_undo(uid)
            await self.screen(uid, chat, 0, f"↩️ חזרת להגדרות המנהל ({r['removed']} שינויים נמחקו).",
                              [[_b("↩️ ביטול האיפוס (10 שניות)", "my:undo")]] if r.get("undo_until") else None)
            return "אופס"
        if action == "undo":
            try:
                r = ucx.undo_reset(uid)
            except RegistryError as e:
                await self.screen(uid, chat)
                return str(e)[:150]
            await self.screen(uid, chat, 0, f"✅ ההתאמות שלך חזרו ({r['restored']}).")
            return "בוטל"
        if action == "rq":                     # the locked ideas the user may ask to control
            lst = ucx.requestable(uid, "bot")
            n = int(arg) if arg.isdigit() else 0
            part = lst[n * PAGE:(n + 1) * PAGE]
            rows = [[_b(("⏳ " if i["pending"] else "🙋 ") + i["name"][:50], f"my:ra:{i['key']}")] for i in part]
            nav = []
            if n > 0:
                nav.append(_b("◀️", f"my:rq:{n - 1}"))
            if (n + 1) * PAGE < len(lst):
                nav.append(_b("▶️", f"my:rq:{n + 1}"))
            await self.bot._send(chat, "🙋 בקשת שליטה\nבחרו תכונה נעולה, והמנהל יקבל בקשה לאשר לכם להסתיר אותה.\n⏳ = כבר ממתינה.",
                                 reply_markup={"inline_keyboard": rows + ([nav] if nav else []) + [[_b("⬅️ חזרה", "my:p:0")]]})
            return ""
        if action == "ra":
            try:
                r = ucx.request(uid, arg)
            except RegistryError as e:
                return str(e)[:150]
            if not r.get("duplicate"):
                from .registry.notify import announce_request
                await announce_request(self.hub, r["id"])
            await self.on_callback(uid, chat, "my:rq:0")
            return "הבקשה נשלחה למנהל" if not r.get("duplicate") else "הבקשה כבר ממתינה"
        if action == "t":
            cur = next((i for i in pol.items_for(uid, "bot") if i["key"] == arg), None)
            try:
                res = pol.set_pref(uid, arg, hidden=not (cur and cur["hidden"]), surface="bot")
            except (Locked, RegistryError) as e:
                await self.screen(uid, chat)
                return str(e)[:150]
            page = 0
            if cur:
                keys = [i["key"] for i in pol.items_for(uid, "bot")]
                page = keys.index(arg) // PAGE if arg in keys else 0
            await self.screen(uid, chat, page)
            return "הוסתר אצלך" if res["hidden"] else "חזר"
        return ""
