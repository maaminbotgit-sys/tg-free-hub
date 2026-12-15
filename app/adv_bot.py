"""Wave 9 in the bot (admins): /kill (adv_state_kill_switch), /snapshots (adv_state_snapshots), /whatif (adv_state_dry_run),
and the av: buttons."""
from __future__ import annotations

import html
import time
from datetime import datetime

from . import features
from .registry.store import RegistryError

ON = features.on


def _d(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m %H:%M") if ts else "—"


class AdvBot:
    def __init__(self, bot):
        self.bot = bot
        self.hub = bot.hub
        self._armed: dict[int, float] = {}         # the kill switch needs a second press within 20 seconds

    async def send(self, chat: int, text: str, markup: dict | None = None):
        return await self.bot._send(chat, text, **({"reply_markup": markup} if markup else {}))

    async def after_command(self, uid: int, chat: int, owner: str) -> None:
        """adv_exp_feedback_inline in the bot: once per user, a few seconds after they used a new idea."""
        c = getattr(self.hub, "advc", None)
        if c is None or not ON("adv_exp_feedback_inline") or owner not in c.fresh():
            return
        if self.hub.db.one("SELECT 1 FROM adv_feedback WHERE key=? AND user_id=?", (owner, int(uid))):
            return
        self.hub.db.x("INSERT OR IGNORE INTO adv_feedback(key,user_id,vote,ts) VALUES(?,?,0,?)", (owner, int(uid), time.time()))
        name = self.hub.core.reg.get(owner)["name"] if self.hub.core.reg.has(owner) else owner
        markup = {"inline_keyboard": [[{"text": "👍", "callback_data": f"av:fb:{owner}:1"[:64]}, {"text": "👎", "callback_data": f"av:fb:{owner}:-1"[:64]}]]}

        async def later():
            import asyncio
            await asyncio.sleep(3)
            await self.send(chat, f"✨ \"{html.escape(name)}\" חדש. מה דעתך?", markup)
        self.hub._spawn(later())

    async def command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        if cmd == "/code" and ON("adv_exp_early_access_codes"):              # anyone: a code for early access
            if not rest.strip():
                await self.send(chat, "🎟 שלחו: /code הקוד-שקיבלתם")
                return True
            try:
                r = self.hub.advc.redeem(uid, rest.strip())
                await self.send(chat, f"🎟 נפתח לך: {html.escape(r['name'])} עד {_d(r['until'])}.")
            except RegistryError as e:
                await self.send(chat, f"⚠️ {e}")
            return True
        if not self.hub.is_admin(uid):
            return False
        a = self.hub.adv
        if cmd == "/kill" and ON("adv_state_kill_switch"):
            k = a.killed()
            if k:
                await self.send(chat, f"🛑 מתג החירום פעיל מאז {_d(k['ts'])} ({k['count']} תכונות כבויות).",
                                {"inline_keyboard": [[{"text": "♻️ החזר את המצב הקודם", "callback_data": "av:unkill"}]]})
                return True
            plan = a.kill(dry_run=True)
            await self.send(chat, f"🛑 מתג חירום: יכבה {plan['count']} תכונות שאינן קריטיות ({len(plan['critical'])} קריטיות נשארות).\n"
                                  "המצב הנוכחי נשמר וחוזרים אליו בלחיצה.",
                            {"inline_keyboard": [[{"text": "🛑 כבה (לחיצה ראשונה)", "callback_data": "av:arm"}]]})
            return True
        if cmd in ("/snapshots", "/snap") and ON("adv_state_snapshots"):
            if rest.strip():
                sid = a.snapshot(rest.strip()[:60], "manual", uid)
                await self.send(chat, f"💾 נשמר צילום מצב #{sid}: {html.escape(rest.strip()[:60])}")
                return True
            items = a.snapshots(limit=8)
            if not items:
                await self.send(chat, "💾 אין צילומי מצב. לשמירה: /snap שם")
                return True
            rows = [[{"text": f"♻️ #{s['id']} {s['name'][:24]} · {_d(s['created_at'])}", "callback_data": f"av:rs:{s['id']}"}] for s in items]
            await self.send(chat, "💾 צילומי מצב (לחיצה מראה מה ישתנה):\nלשמירה חדשה: /snap שם", {"inline_keyboard": rows})
            return True
        if cmd == "/whatif" and ON("adv_state_dry_run"):
            parts = rest.split()
            if not parts:
                await self.send(chat, "שימוש: /whatif מזהה_תכונה [off|on|cancelled]")
                return True
            st = parts[1] if len(parts) > 1 and parts[1] in ("on", "off", "cancelled") else "off"
            try:
                r = a.dry_run([parts[0]], st)
            except RegistryError as e:
                await self.send(chat, f"⚠️ {e}")
                return True
            await self.send(chat, self.dry_text(r))
            return True
        return False

    @staticmethod
    def dry_text(r: dict) -> str:
        verb = "יופעלו" if r["appear"] else "יכובו"
        lines = [f"🔮 מה יקרה ({'הפעלה' if r['appear'] else 'כיבוי'}):"]
        if r["changes"]:
            lines.append(f"{verb}: " + ", ".join(html.escape(c["name"]) for c in r["changes"][:12]))
        else:
            lines.append("שום מתג לא ישתנה.")
        if r["also_on"]:
            lines.append("יופעלו גם (תלויות): " + ", ".join(html.escape(x["name"]) for x in r["also_on"][:10]))
        if r["dependents_stop"]:
            lines.append("יפסיקו לעבוד (תלויים): " + ", ".join(html.escape(x["name"]) for x in r["dependents_stop"][:10]))
        lines.append(f"כפתורים ש{'יופיעו' if r['appear'] else 'ייעלמו'}: {r['buttons_count']} · בפריסות: {r['placed_in_layouts']}")
        lines.append(f"משתמשים פעילים (30 יום): {r['users_active_30d']} · עם התאמה אישית לתכונה: {r['users_with_prefs']}")
        for w in r["warnings"]:
            lines.append("⚠️ " + html.escape(w))
        return "\n".join(lines)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str) -> bool:
        if not data.startswith("av:"):
            return False
        if data.startswith("av:fb:") and ON("adv_exp_feedback_inline"):    # anyone: 👍 / 👎 on a new idea
            p = data.split(":")
            try:
                self.hub.advc.vote(uid, p[2], int(p[3]))
                toast = "תודה! 🙏"
            except (RegistryError, ValueError, IndexError) as e:
                toast = str(e)
            try:
                await self.hub.tg.call("answerCallbackQuery", callback_query_id=cb_id, text=toast[:180])
            except Exception:  # noqa: BLE001
                pass
            return True
        if not self.hub.is_admin(uid):
            return True
        a, p, toast = self.hub.adv, data.split(":"), ""
        try:
            if p[1] == "arm" and ON("adv_state_kill_switch"):
                self._armed[uid] = time.time()
                await self.send(chat, "⚠️ בטוח? כל התכונות שאינן קריטיות יכובו עכשיו.",
                                {"inline_keyboard": [[{"text": "🛑 כן, כבה הכל (לחיצה שנייה)", "callback_data": "av:kill"}]]})
            elif p[1] == "kill" and ON("adv_state_kill_switch"):
                if time.time() - self._armed.pop(uid, 0) > 20:
                    toast = "עבר הזמן. שלחו /kill שוב"
                else:
                    r = a.kill(uid)
                    await self.send(chat, f"🛑 כובו {r['count']} תכונות. להחזרה: /kill")
            elif p[1] == "unkill" and ON("adv_state_kill_switch"):
                a.unkill(uid)
                toast = "♻️ המצב הקודם הוחזר"
            elif p[1] == "rs" and ON("adv_state_snapshots"):
                d = a.snap_diff(int(p[2]))
                if not d["count"]:
                    toast = "אין הבדל מהמצב הנוכחי"
                else:
                    names = {f["key"]: f["name"] for f in a.reg.all()}
                    lines = [f"♻️ שחזור #{p[2]} ישנה {d['count']} דברים:"]
                    lines += [f"• {html.escape(names.get(k, k))}: {o} ← {n}" for k, o, n in d["states"][:15]]
                    lines += [f"• פריסה {s}: גרסה {o} ← {n}" for s, o, n in d["layouts"]]
                    await self.send(chat, "\n".join(lines), {"inline_keyboard": [[{"text": "✅ שחזר", "callback_data": f"av:ok:{p[2]}"}]]})
            elif p[1] == "ap" and len(p) > 3:                       # adv_state_approval
                r = self.hub.advm.decide(int(p[2]), uid, p[3] == "1")
                toast = "✅ אושר" if r["status"] == "approved" else "✋ נדחה"
            elif p[1] == "sw" and len(p) > 3 and ON("adv_adapt_conflict_resolve"):
                self.hub.advm.swap_conflict(p[2], p[3], uid)
                toast = "🔁 הוחלף"
            elif p[1] == "ok" and ON("adv_state_snapshots"):
                r = a.restore(int(p[2]), uid)
                toast = f"♻️ שוחזר ({len(r['changes'])} מתגים)"
        except (RegistryError, ValueError, IndexError) as e:
            toast = f"⚠️ {e}"
        try:
            await self.hub.tg.call("answerCallbackQuery", callback_query_id=cb_id, text=str(toast)[:180])
        except Exception:  # noqa: BLE001
            pass
        return True


def register_entries() -> None:
    from .registry.surfaces import callback, cmd, register_feature
    register_feature("adv_state_kill_switch", bot=[cmd("kill", "🛑 מתג חירום", roles="admin", order=110), callback("av:arm"),
                                                   callback("av:kill"), callback("av:unkill")])
    register_feature("adv_state_snapshots", bot=[cmd("snapshots", "💾 צילומי מצב", roles="admin", order=111), callback("av:rs"),
                                                 callback("av:ok")])
    register_feature("adv_state_dry_run", bot=[cmd("whatif", "🔮 מה יקרה אם", roles="admin", order=112)])
    register_feature("adv_state_approval", bot=[callback("av:ap")])
    register_feature("adv_exp_feedback_inline", bot=[callback("av:fb")])
    register_feature("adv_adapt_conflict_resolve", bot=[callback("av:sw")])
