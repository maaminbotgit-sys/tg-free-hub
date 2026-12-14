"""Telegram front-end for phone control: approval cards (screenshot + Hebrew explanation + buttons)."""
import logging

from ..telegram import TGError
from .agent import PhoneError, render_audit

log = logging.getLogger("phone.tg")


def _b(text, data):
    return {"text": text, "callback_data": data}


class PhoneTgUI:
    def __init__(self, hub, bot):
        self.hub, self.bot = hub, bot
        self.phone = hub.phone
        self.phone.add_listener(self.on_event)

    # ------------------------------------------------------------------ events -> Telegram
    def _targets(self) -> list[int]:
        return [self.phone.chat] if self.phone.chat else sorted(self.hub.s.admin_ids)[:1]

    async def _say(self, text, rows=None):
        for chat in self._targets():
            try:
                await self.hub.tg.send_message(chat, text, **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))
            except TGError as e:
                log.warning("phone notify failed: %s", e)

    async def _photo(self, jpg, caption, rows):
        for chat in self._targets():
            try:
                if jpg:
                    await self.hub.tg.send_photo_bytes(chat, jpg, caption, {"inline_keyboard": rows})
                else:
                    await self._say(caption, rows)
            except TGError as e:
                log.warning("phone photo failed: %s", e)

    def _stop_row(self):
        return [_b("🛑 עצירת חירום", f"ph:stop:{self.phone.sid}:0")]

    async def on_event(self, ev: dict) -> None:
        t, sid, step = ev["type"], ev["sid"], ev["step"]
        if t == "proposal":
            lines = [f"🤖 צעד {step}", f"▶️ אני עומד: {ev['what']}"]
            if ev.get("why"):
                lines.append(f"💭 למה: {ev['why']}")
            if ev.get("observation"):
                lines.append(f"👁 אני רואה: {ev['observation']}")
            if ev.get("approve_what"):
                lines.append(f"✅ מה אתה מאשר: {ev['approve_what']}")
            for f in ev.get("flags", []):
                lines.append(f"⚠️ שים לב: {f}")
            lines.append("\nשום דבר לא יבוצע לפני שתאשר.")
            await self._photo(ev["jpg"], "\n".join(lines), [
                [_b("✅ אשר ביצוע", f"ph:ok:{sid}:{step}"), _b("❌ דחה", f"ph:no:{sid}:{step}")],
                [_b("✏️ הנחיה חדשה", f"ph:guide:{sid}:{step}"), _b("🖐 שליטה ידנית", f"ph:man:{sid}:{step}")],
                self._stop_row()])
        elif t == "problem":
            head = "❓ שאלה מהסוכן" if ev.get("kind") == "question" else "⚠️ עצרתי: זיהיתי בעיה"
            await self._photo(ev["jpg"], f"{head}\n\n{ev['what']}\n\nלא אמשיך בלי הנחיה ממך.", [
                [_b("🔁 נסה שוב", f"ph:retry:{sid}:{step}"), _b("✏️ הנחיה חדשה", f"ph:guide:{sid}:{step}")],
                [_b("🖐 שליטה ידנית", f"ph:man:{sid}:{step}")], self._stop_row()])
        elif t == "alert":
            await self._say(ev["text"])
        elif t == "state" and ev["state"] in ("done", "stopped"):
            icon = "🏁 המשימה הסתיימה" if ev["state"] == "done" else "🛑 הסוכן נעצר ואין לו שליטה במכשיר"
            await self._say(f"{icon}\n{ev.get('summary', '')}", [[_b("📜 יומן פעולות", f"ph:log:{sid}:0"),
                                                                 _b("📱 תפריט הטלפון", "ph:menu:0:0")]])

    # ------------------------------------------------------------------ buttons
    async def menu(self, chat: int) -> None:
        st = self.phone.status()
        names = {"idle": "פנוי", "thinking": "חושב", "awaiting_approval": "ממתין לאישורך", "executing": "מבצע",
                 "manual": "שליטה ידנית", "needs_help": "ממתין להנחיה", "stopped": "נעצר", "done": "הסתיים", "error": "שגיאה"}
        txt = [f"📱 שליטה בטלפון · מצב: {names.get(st['state'], st['state'])}"]
        if st["running"]:
            txt.append(f"🎯 משימה: {st['goal']} (צעד {st['step']})")
        txt.append(f"מצב אישור: {'כל פעולה' if self.phone.s.phone_mode == 'all' else 'פעולות קריטיות (לחיצה, הקלדה, מקשים, פתיחת אפליקציה)'}")
        if not self.phone.s.phone_enabled:
            txt.append("⚠️ הפיצ'ר כבוי. הגדר PHONE_ENABLED=true (ראה PHONE_HE.md).")
        rows = [[_b("🎯 משימה חדשה", "ph:new:0:0"), _b("📸 מה רואים עכשיו", "ph:snap:0:0")],
                [_b("📜 יומן פעולות", f"ph:log:{st['sid']}:0"), _b("⚙️ מצב אישור", "ph:mode:0:0")],
                [_b("🛑 עצירת חירום", f"ph:stop:{st['sid']}:0")]]
        await self.hub.tg.send_message(chat, "\n".join(txt), reply_markup={"inline_keyboard": rows})

    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        _, act, sid, step = (data.split(":") + ["", "0", "0"])[:4]
        sid, step = int(sid or 0), int(step or 0)
        ph = self.phone
        try:
            if act == "stop":
                await ph.stop("עצירת חירום מהבוט")
                return "נעצר"
            if act == "menu":
                await self.menu(chat)
                return ""
            if sid and sid != ph.sid and act in ("ok", "no", "guide", "man", "retry"):
                return "הכרטיס ישן"
            if act == "ok":
                await ph.approve(step)
                return "אושר, מבצע"
            if act == "no":
                await ph.reject(step, "")
                return "נדחה"
            if act == "retry":
                await ph.retry(step)
                return "מנסה שוב"
            if act == "guide":
                self.bot.pending[uid] = "phone_guide"
                await self.hub.tg.send_message(chat, "✏️ כתוב את ההנחיה החדשה (למשל: תלחץ על הכפתור העליון במקום).")
                return "כתוב הנחיה"
            if act == "man":
                await ph.manual(True)
                await self.manual_panel(chat)
                return "שליטה ידנית"
            if act == "m":                       # manual panel buttons: ph:m:<action>:0 (sid field reused as action name)
                return ""
            if act == "new":
                self.bot.pending[uid] = "phone_goal"
                await self.hub.tg.send_message(chat, "🎯 מה לעשות בטלפון? למשל: פתח הגדרות והפעל Wi-Fi")
                return "כתוב משימה"
            if act == "snap":
                jpg = await ph.snapshot(720)
                await self.hub.tg.send_photo_bytes(chat, jpg, "📸 המסך כרגע")
                return "נשלח"
            if act == "log":
                await self.hub.tg.send_message(chat, render_audit(ph.audit(sid or None)))
                return ""
            if act == "mode":
                ph.s.phone_mode = "critical" if ph.s.phone_mode == "all" else "all"
                await self.hub.tg.send_message(chat, "⚙️ מצב אישור: " + ("כל פעולה, כולל גלילה" if ph.s.phone_mode == "all"
                                                                       else "פעולות קריטיות בלבד") + " (חל על הסשן הבא)")
                return "עודכן"
        except PhoneError as e:
            await self.hub.tg.send_message(chat, f"❌ {e}")
            return "שגיאה"
        return ""

    async def manual_panel(self, chat: int) -> None:
        rows = [[_b("⬅️ חזרה", "phm:key:back"), _b("🏠 בית", "phm:key:home")],
                [_b("🔼 גלול למעלה", "phm:swipe:up"), _b("🔽 גלול למטה", "phm:swipe:down")],
                [_b("📸 רענן תצוגה", "phm:snap:0")],
                [_b("↩️ החזר שליטה לסוכן", "phm:back:0")], [_b("🛑 עצירת חירום", f"ph:stop:{self.phone.sid}:0")]]
        await self.hub.tg.send_message(chat, "🖐 אתה בשליטה ידנית. לשליטה מדויקת (לחיצה על נקודה בתמונה) פתח את לוח "
                                              "הטלפון באפליקציה. כאן אפשר לנווט בסיסית.", reply_markup={"inline_keyboard": rows})

    async def on_manual_callback(self, uid: int, chat: int, data: str) -> str:
        _, act, arg = (data.split(":") + ["", ""])[:3]
        ph = self.phone
        try:
            if act == "key":
                await ph.manual_action("key", key=arg)
            elif act == "swipe":
                y1, y2 = (700, 300) if arg == "down" else (300, 700)
                await ph.manual_action("swipe", x=500, y=y1, x2=500, y2=y2)
            elif act == "snap":
                await self.hub.tg.send_photo_bytes(chat, await ph.snapshot(720), "📸 המסך כרגע")
            elif act == "back":
                await ph.manual(False)
                return "השליטה חזרה לסוכן"
        except PhoneError as e:
            await self.hub.tg.send_message(chat, f"❌ {e}")
            return "שגיאה"
        return "בוצע"
