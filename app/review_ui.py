"""The review queue (/review) and "🛡 כללי סינון" (/filters) in the bot, for admins (2.32.0).

/review   one file at a time: what the bot read, the group, size and length, the score and its reasons.
          ✅ אשר · ❌ דחה · ✏️ כותר אחר (type the right name) · ⏭ הבא · 🎬/🎵 movies or songs.
/filters  each signal: פסול / לתור בדיקה / התעלם (a tap cycles), the score limits, and one tap to refuse short and
          vertical clips (length, shape and size are never refused unless the admin chooses it here).
"""
from __future__ import annotations

from .accuracy import ACTIONS, SIGNALS

ORDER = ["reject", "review", "ignore"]
ICON = {"reject": "🚫", "review": "🔎", "ignore": "⚪️"}


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def _mb(n: int) -> str:
    return f"{n / 2**30:.1f}GB" if n >= 2**30 else f"{n // 2**20}MB" if n else "?"


class ReviewUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot

    @property
    def acc(self):
        return self.hub.acc

    async def _show(self, chat: int, mid: int | None, text: str, rows: list) -> None:
        if mid:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text, reply_markup={"inline_keyboard": rows})
                return
            except Exception:  # noqa: BLE001
                pass
        await self.bot._send(chat, text, reply_markup={"inline_keyboard": rows})

    # ------------------------------------------------------------------ the queue
    async def screen(self, uid: int, chat: int, kind: str = "movie", offset: int = 0, mid: int | None = None) -> None:
        counts = self.acc.counts()
        items = self.acc.pending(kind, 1, offset)
        other = "song" if kind == "movie" else "movie"
        head = f"🔎 תור הבדיקה · 🎬 {counts.get('movie', 0):,} · 🎵 {counts.get('song', 0):,}"
        switch = [_b("🎵 שירים" if kind == "movie" else "🎬 סרטים", f"rv:k:{other}")]
        if not items:
            return await self._show(chat, mid, head + "\n\nאין כרגע קבצים שמחכים להחלטה.", [switch])
        it = items[0]
        reasons = "\n".join(f"   • {r['he']}" for r in it["reasons"]) or "   • ציון באמצע"
        lines = [head, "", f"{'🎬' if kind == 'movie' else '🎵'} {it['guess'] or 'לא זוהה שם'}",
                 f"📄 {it['name'][:120] or '—'}"]
        if it["caption"]:
            lines.append(f"💬 {it['caption'][:300]}")
        lines += [f"👥 {it['group'] or it['chat_id']} · 💾 {_mb(it['size'])} · ⏱ {it['duration'] // 60} דק'",
                  f"📊 ציון {it['score']}/100. הסיבות:", reasons]
        rows = [[_b("✅ אשר", f"rv:a:{it['id']}:{offset}"), _b("❌ דחה", f"rv:r:{it['id']}:{offset}")],
                [_b("✏️ כותר אחר", f"rv:t:{it['id']}"), _b("⏭ הבא", f"rv:n:{kind}:{offset + 1}")], switch]
        await self._show(chat, mid, "\n".join(lines), rows)

    # ------------------------------------------------------------------ the rules
    def rules_view(self) -> tuple[str, list]:
        rules = self.acc.rules()
        hi, lo = self.acc.limits()
        lines = ["🛡 כללי סינון", "",
                 "לכל סימן: מה קורה לקובץ שיש בו. לחיצה מחליפה: 🚫 פסול · 🔎 לתור בדיקה · ⚪️ התעלם.",
                 f"ציון {hi} ומעלה נכנס לקטלוג לבד, {lo}-{hi - 1} לתור הבדיקה, מתחת ל-{lo} נדחה.",
                 "אורך, רזולוציה, צורה וגודל לא פוסלים קובץ לבד, אלא אם בחרת כאן \"פסול\"."]
        rows = [[_b(f"{ICON[rules[c]]} {he} · {ACTIONS[rules[c]]}", f"fr:c:{c}")] for c, (he, _w, _p) in SIGNALS.items()]
        rows.append([_b("⚡ לפסול קליפים קצרים ואנכיים", "fr:p:clips")])
        rows.append([_b("↩️ הכול לתור בדיקה (ברירת המחדל)", "fr:p:default")])
        return "\n".join(lines), rows

    async def rules_screen(self, chat: int, mid: int | None = None) -> None:
        text, rows = self.rules_view()
        await self._show(chat, mid, text, rows)

    # ------------------------------------------------------------------ buttons
    async def on_callback(self, uid: int, chat: int, data: str, mid: int | None) -> str:
        if not self.hub.is_admin(uid):
            return "למנהלים בלבד"
        p = data.split(":")
        if p[0] == "fr":
            if p[1] == "c" and len(p) > 2 and p[2] in SIGNALS:
                cur = self.acc.rules()[p[2]]
                self.acc.set_rule(p[2], ORDER[(ORDER.index(cur) + 1) % len(ORDER)])
            elif p[1] == "p" and len(p) > 2:
                for c in SIGNALS:
                    self.acc.set_rule(c, "review")
                if p[2] == "clips":
                    for c in ("length_far", "portrait", "tiny_size"):
                        self.acc.set_rule(c, "reject")
            await self.rules_screen(chat, mid)
            return "נשמר"
        act = p[1] if len(p) > 1 else ""
        if act == "k":
            await self.screen(uid, chat, p[2] if len(p) > 2 else "movie", 0, mid)
            return ""
        if act == "n":
            await self.screen(uid, chat, p[2], int(p[3]) if len(p) > 3 and p[3].isdigit() else 0, mid)
            return ""
        if act in ("a", "r") and len(p) > 2 and p[2].isdigit():
            row = self.hub.db.one("SELECT kind FROM review_queue WHERE id=?", (int(p[2]),))
            try:
                res = await self.acc.apply(int(p[2]), uid, act == "a")
            except ValueError as e:
                return str(e)
            kind = row["kind"] if row else "movie"
            await self.screen(uid, chat, kind, max(0, int(p[3]) if len(p) > 3 and p[3].isdigit() else 0), mid)
            return "כבר טופל" if res.get("already") else ("אושר ✅" if act == "a" else "נדחה")
        if act == "t" and len(p) > 2 and p[2].isdigit():
            self.bot.pending[uid] = f"rv_title:{p[2]}"
            await self.bot._send(chat, "✏️ כתבו את השם הנכון (אפשר עם שנה, למשל: הסנדק 1972)")
            return ""
        return ""

    async def typed_title(self, uid: int, chat: int, rid: int, text: str) -> None:
        try:
            res = await self.acc.apply(rid, uid, True, title=text.strip()[:200])
        except ValueError as e:
            return await self.bot._send(chat, f"❌ {e}")
        await self.bot._send(chat, "✅ נשמר עם השם החדש." if not res.get("already") else "הפריט כבר טופל.")
        row = self.hub.db.one("SELECT kind FROM review_queue WHERE id=?", (rid,))
        await self.screen(uid, chat, row["kind"] if row else "movie")
