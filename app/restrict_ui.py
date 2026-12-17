"""The owner's settings in the bot (2.31.0): 🎭 visible genres (/genres) and 🔞 who may see 18+ (/restricted).

Only the owner (restrict.is_owner) sees these screens and can change them; every change is checked again on the
server. The same settings are in the admin app (GET/PUT /api/owner/genres, /api/owner/adult).
"""
from __future__ import annotations

from .movies import genres as G
from .restrict import ADULT_GENRE, AUDIENCES

PAGE = 8
AUD_ICON = {"user": "👤", "admin": "🛡", "main": "👑"}


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def all_genres() -> list[tuple[int, str]]:
    return [(g, n) for g, n in G.NAMES.items() if g != ADULT_GENRE]


class RestrictUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot

    def _r(self):
        return self.hub.restrict

    async def screen(self, uid: int, chat: int, which: str = "genres", page: int = 0, mid: int | None = None) -> None:
        text, rows = (self.genres_view(page) if which == "genres" else self.adult_view())
        if mid:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text,
                                       reply_markup={"inline_keyboard": rows})
                return
            except Exception:  # noqa: BLE001
                pass
        await self.bot._send(chat, text, reply_markup={"inline_keyboard": rows})

    def genres_view(self, page: int = 0) -> tuple[str, list]:
        r = self._r()
        rules = r.genre_rules()
        gl = all_genres()
        pages = max(1, -(-len(gl) // PAGE))
        page = max(0, min(page, pages - 1))
        lines = ["🎭 ז'אנרים גלויים", "",
                 "לכל ז'אנר: למי הוא מופיע. ✅ מופיע · 🚫 מוסתר.",
                 f"{AUD_ICON['user']} משתמשים · {AUD_ICON['admin']} מנהלים · {AUD_ICON['main']} המנהל הראשי",
                 "את ההגדרה רואה ומשנה רק הבעלים, והיא נאכפת בשרת בכל מקום.",
                 f"ז'אנר מוסתר מסתיר {'גם את הכותרים שלו' if r.titles_too() else 'רק את השורה והעמוד שלו (הכותרים נשארים)'}."]
        hidden_n = sum(1 for g, _ in gl if rules.get(g))
        if hidden_n:
            lines.append(f"\nמוסתרים כרגע: {hidden_n} ז'אנרים.")
        rows = []
        for g, name in gl[page * PAGE:(page + 1) * PAGE]:
            hid = rules.get(g, [])
            rows.append([_b(name[:18], f"gv:i:{g}")] + [
                _b(("🚫" if a in hid else "✅") + AUD_ICON[a], f"gv:t:{g}:{a}:{page}") for a in AUDIENCES])
        nav = []
        if page > 0:
            nav.append(_b("⬅️ הקודם", f"gv:g:{page - 1}"))
        nav.append(_b(f"{page + 1}/{pages}", f"gv:g:{page}"))
        if page < pages - 1:
            nav.append(_b("הבא ➡️", f"gv:g:{page + 1}"))
        rows.append(nav)
        rows.append([_b(("✅" if r.titles_too() else "⬜") + " להסתיר גם את הכותרים של ז'אנר מוסתר", f"gv:tt:{page}")])
        rows.append([_b("🔞 מי רואה 18+", "gv:a")])
        return "\n".join(lines), rows

    def adult_view(self) -> tuple[str, list]:
        r = self._r()
        allowed = sorted(r.adult_allowed())
        lines = ["🔞 קבצים שסומנו 18+", "",
                 "רק הבעלים רואה אותם, ורק משתמשים שהוא אישר כאן בשמם. ברירת המחדל: אף אחד.",
                 "לאף מנהל, גם לא למנהל הראשי, אין ז'אנר ארוטי. הז'אנר \"18+\" מופיע לבעלים בלבד.",
                 "תוכן מיני שמעורבים בו קטינים (או חשד לכך) לא נכנס לקטלוג בכלל, ואין דרך לאשר אותו.", ""]
        if allowed:
            lines.append("מאושרים כרגע: " + ", ".join(str(u) for u in allowed))
        else:
            lines.append("מאושרים כרגע: אף אחד.")
        lines += ["", "הוספה: /restricted add מזהה_משתמש", "הסרה: /restricted remove מזהה_משתמש"]
        rows = [[_b(f"➖ {u}", f"gv:ar:{u}")] for u in allowed[:20]]
        rows.append([_b("🎭 ז'אנרים גלויים", "gv:g:0")])
        return "\n".join(lines), rows

    async def command(self, uid: int, chat: int, rest: str) -> None:
        parts = rest.split()
        r = self._r()
        if len(parts) == 2 and parts[0] in ("add", "remove") and parts[1].isdigit():
            cur = r.adult_allowed()
            cur = cur | {int(parts[1])} if parts[0] == "add" else cur - {int(parts[1])}
            r.set_adult_allowed(uid, cur)
        await self.screen(uid, chat, "adult")

    async def on_callback(self, uid: int, chat: int, data: str, mid: int | None) -> str:
        r = self._r()
        if not r.is_owner(uid):
            return "רק הבעלים יכול לשנות את ההגדרה הזו."
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        if act == "g":
            await self.screen(uid, chat, "genres", int(p[2]) if len(p) > 2 and p[2].isdigit() else 0, mid)
            return ""
        if act == "t" and len(p) >= 4:
            g, aud = int(p[2]), p[3]
            cur = set(r.genre_rules().get(g, []))
            cur ^= {aud}
            r.set_genre(uid, g, sorted(cur))
            await self.screen(uid, chat, "genres", int(p[4]) if len(p) > 4 and p[4].isdigit() else 0, mid)
            return "עודכן"
        if act == "tt":
            r.set_titles_too(uid, not r.titles_too())
            await self.screen(uid, chat, "genres", int(p[2]) if len(p) > 2 and p[2].isdigit() else 0, mid)
            return "עודכן"
        if act == "i":
            name = G.NAMES.get(int(p[2]), "") if len(p) > 2 and p[2].isdigit() else ""
            return f"{name}: לחצו על הסמלים כדי להסתיר או להציג"
        if act == "a":
            await self.screen(uid, chat, "adult", mid=mid)
            return ""
        if act == "ar" and len(p) > 2 and p[2].isdigit():
            r.set_adult_allowed(uid, r.adult_allowed() - {int(p[2])})
            await self.screen(uid, chat, "adult", mid=mid)
            return "הוסר"
        return ""
