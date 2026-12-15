"""Wave 6 A in the bot: /invite /top /me /quote /anon /poll, /start ref_ and wt_, the cm: buttons, group /movie."""
from __future__ import annotations

import re

from . import features

ON = features.on


class CommunityBot:
    def __init__(self, bot):
        self.bot = bot
        self.hub = bot.hub
        self.cm = bot.hub.community

    async def send(self, chat: int, text: str, markup: dict | None = None):
        return await self.bot._send(chat, text, **({"reply_markup": markup} if markup else {}))

    async def command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        """-> True when handled."""
        cm = self.cm
        if cmd == "/start" and rest.startswith("ref_"):
            return False                                  # recorded in on_private; the normal /start follows
        if cmd == "/start" and rest.startswith("wt_") and ON("watch_together"):
            try:
                mid = await cm.watch_join(uid, rest[3:])
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}")
                return True
            await self.send(chat, "🍿 הצטרפת לצפייה משותפת! הנה הכותר. כשהחבר ילחץ \"מתחילים\", תקבלו הודעה.")
            await self.bot.command(uid, chat, f"/start mv_{mid}")
            return True
        if cmd in ("/invite", "/share") and (ON("share_bot_button") or ON("invite_links")):
            link = await cm.invite_link(uid)
            if not link:
                await self.send(chat, "הבוט עוד לא מוכן לקישורים. נסו שוב בעוד רגע.")
                return True
            extra = f"\nעל כל חבר שמצטרף מקבלים עוד {cm_bonus()} הורדות ביום." if ON("referral_rewards") else ""
            await self.send(chat, f"🤝 הקישור האישי שלך:\n{link}\n\nהבאת עד עכשיו {cm.invited(uid)} חברים.{extra}",
                            {"inline_keyboard": [[{"text": "📤 שליחה לחבר", "url": "https://t.me/share/url?url=" + _q(link)
                                                   + "&text=" + _q("בוט שווה לסרטים ומוזיקה 🎬🎵")}]]})
            return True
        if cmd == "/top" and ON("leaderboard_inviters"):
            top = cm.leaderboard()
            lines = [f"{i + 1}. {x['name']} · {x['count']}" for i, x in enumerate(top)] or ["עוד אין. היו הראשונים: /invite"]
            await self.send(chat, "🏆 מי הביא הכי הרבה חברים:\n" + "\n".join(lines))
            return True
        if cmd in ("/me", "/profile") and (ON("profile_card") or ON("badges") or ON("daily_streak")):
            await self.send(chat, self.profile_text(uid))
            return True
        if cmd == "/quote" and ON("quote_of_day"):
            sub = rest.strip() not in ("off", "0", "stop")
            cm.quote_sub(uid, sub)
            q, film = cm.quote_today()
            await self.send(chat, (f"🎬 הציטוט של היום:\n„{q}”\n— {film}\n\n" if sub else "")
                            + ("🔔 תקבלו ציטוט כל בוקר. הפסקה: /quote off" if sub else "🔕 לא תקבלו יותר ציטוטים."))
            return True
        if cmd == "/votes" and ON("community_requests_vote"):
            items = cm.open_requests(uid)[:15]
            if not items:
                await self.send(chat, "אין בקשות פתוחות. בקשה חדשה: /request שם הסרט")
                return True
            rows = [[{"text": f"{'✅' if it['mine'] else '👍'} {it['votes']} · {it['query'][:40]}", "callback_data": f"cm:vote:{it['id']}"}] for it in items]
            await self.send(chat, "🙋 סרטים שמבקשים. לחצו על מה שגם אתם רוצים:", {"inline_keyboard": rows})
            return True
        if cmd == "/clearsearch" and ON("search_history_clear"):
            for k in (f"last:{uid}", f"recent_q:{uid}"):
                self.hub.db.x("DELETE FROM meta WHERE k=?", (k,))
            await self.send(chat, "🧹 היסטוריית החיפוש נמחקה.")
            return True
        if cmd == "/anon" and ON("anonymous_feedback"):
            try:
                cm.add_feedback(None, rest, anon=True)
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}. כתבו: /anon ההודעה")
                return True
            await self.hub.notify_admins(f"🕶 משוב אנונימי:\n{' '.join(rest.split())[:800]}")
            await self.send(chat, "🙏 נשלח בלי השם שלך.")
            return True
        if cmd == "/poll" and self.hub.is_admin(uid) and ON("polls"):
            if not rest:
                res = cm.poll_results()[:5]
                body = "\n\n".join(f"#{p['id']} {p['question']} (נשלח ל-{p['sent']})\n" + "\n".join(f"  {o['text']}: {o['votes']}" for o in p["options"]) for p in res)
                await self.send(chat, (body or "עוד אין סקרים.") + "\n\nחדש: /poll שאלה | תשובה | תשובה")
                return True
            parts = [p.strip() for p in rest.split("|")]
            try:
                pid = cm.poll_create(parts[0], parts[1:])
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}")
                return True
            await self.send(chat, f"📊 הסקר נוצר (#{pid}). לשלוח לכל המשתמשים הפעילים?",
                            {"inline_keyboard": [[{"text": "📤 שליחה", "callback_data": f"cm:psend:{pid}"}]]})
            return True
        if cmd == "/feedback" and ON("feedback_form") and rest.strip():
            try:
                cm.add_feedback(uid, rest)
            except ValueError:
                return False
            return False                                  # the old /feedback still tells the admins
        return False

    def profile_text(self, uid: int) -> str:
        p = self.cm.profile(uid)
        lines = [f"👤 {self.cm.display(uid)}"]
        if "stats" in p:
            s = p["stats"]
            lines.append(f"🎬 {s['movies']} כותרים · 🎵 {s['songs']} השמעות · 📅 {s['days']} ימי שימוש")
        if "streak" in p:
            lines.append(f"🔥 רצף: {p['streak']['now']} ימים (שיא: {p['streak']['best']})")
        if "badges" in p:
            got = [b["title"] for b in p["badges"] if b["has"]]
            lines.append("🏅 " + (" · ".join(got) if got else "עוד אין תגים"))
        if "invited" in p:
            lines.append(f"🤝 הבאת {p['invited']} חברים")
        if p.get("bonus"):
            lines.append(f"🎁 בונוס יומי: +{p['bonus']}")
        return "\n".join(lines)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str) -> bool:
        if not data.startswith("cm:"):
            return False
        _, act, arg = (data.split(":", 2) + ["", ""])[:3]
        toast = ""
        if act == "rate" and ON("rating_prompt"):
            n = int(arg or 0)
            try:
                self.cm.add_feedback(uid, f"דירוג: {n}/5", kind="rating") if ON("feedback_form") else None
            except ValueError:
                pass
            if n <= 3:
                self.bot.pending[uid] = "feedback"
                await self.send(chat, "תודה! מה הכי חסר או מפריע? כתבו בהודעה אחת והיא תגיע למנהל.")
            else:
                toast = "תודה! 🙏"
                if ON("share_bot_button"):
                    await self.command(uid, chat, "/invite", "")
        elif act == "quote":
            self.cm.quote_sub(uid, arg == "1")
            toast = "הציטוטים הופסקו" if arg != "1" else "נרשמת"
        elif act == "vote" and arg.isdigit():
            try:
                n = self.cm.vote_request(uid, int(arg))
                toast = f"👍 הצבעת ({n})"
            except ValueError as e:
                toast = str(e)
        elif act == "psend" and self.hub.is_admin(uid) and arg.isdigit():
            await self.hub.tg.call("answerCallbackQuery", callback_query_id=cb_id, text="שולח…")
            n = await self.cm.poll_send(int(arg))
            await self.send(chat, f"📊 הסקר נשלח ל-{n} משתמשים. התוצאות: /poll")
            return True
        elif act == "wgo":
            try:
                n = await self.cm.watch_go(uid, arg)
                toast = f"▶️ נשלח ל-{n}"
            except ValueError as e:
                toast = str(e)
        elif act == "wt" and arg.isdigit():
            try:
                tok = self.cm.watch_invite(uid, int(arg))
                bot = await self.hub.bot_username()
                link = f"https://t.me/{bot}?start=wt_{tok}"
                await self.send(chat, f"🍿 שלחו לחבר את הקישור. כשהוא יצטרף, תקבלו הודעה:\n{link}",
                                {"inline_keyboard": [[{"text": "📤 שליחה לחבר", "url": "https://t.me/share/url?url=" + _q(link)
                                                       + "&text=" + _q("בוא נראה ביחד 🍿")}]]})
            except ValueError as e:
                toast = str(e)
        try:
            await self.hub.tg.call("answerCallbackQuery", callback_query_id=cb_id, text=toast[:180])
        except Exception:  # noqa: BLE001
            pass
        return True

    def title_rows(self, uid: int, mid: int) -> list:
        """Buttons under a title (bot): 🍿 watch together, 💌 recommend to a friend."""
        rows = []
        row = []
        if ON("watch_together"):
            row.append({"text": "🍿 צפייה עם חבר", "callback_data": f"cm:wt:{mid}"})
        if ON("friends_recs"):
            row.append({"text": "💌 להמליץ לחבר", "switch_inline_query": f"mv_{mid}"})
        if row:
            rows.append(row)
        return rows


def cm_bonus() -> int:
    from .community import INVITE_BONUS
    return INVITE_BONUS


def _q(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")


def is_ref_start(text: str) -> bool:
    return bool(re.fullmatch(r"/start ref_\d+", text.strip()))
