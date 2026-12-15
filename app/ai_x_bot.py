"""Wave 8 A in the bot: /recs /persona /context /safe /tip /trivia /exportchat /prompts /saveprompt /digest /myweek /find /compare,
the admin's /aitools, the 🧠 row on a title card, and the ax: buttons."""
from __future__ import annotations

import html

from . import features
from .ai_x import MOODS, PERSONAS

ON = features.on
TITLE_BTNS = [("summary", "📖 תקציר"), ("spoiler_free", "🙈 בלי ספוילרים"), ("review", "👍👎 ביקורת קצרה"), ("ending", "🔚 הסבר הסוף"),
              ("glossary", "📚 מונחים"), ("short", "✨ במשפט אחד"), ("overview_he", "🌐 תקציר בעברית")]


class AIXBot:
    def __init__(self, bot):
        self.bot = bot
        self.hub = bot.hub

    async def send(self, chat: int, text: str, rows=None):
        return await self.bot._send(chat, text, **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))

    def title_row(self, it: dict) -> list:
        """One 🧠 button under a title card, when any AI tool for titles is on."""
        if any(ON(self.hub.aix.KINDS[k][0]) for k, _ in TITLE_BTNS) or ON("ai_compare_titles"):
            return [[{"text": "🧠 העוזר על הכותר", "callback_data": f"ax:t:{it['id']}"}]]
        return []

    def cards_rows(self, items: list[dict]) -> list:
        return [[{"text": f"{'📺' if c.get('type') == 'series' else '🎬'} {c['title'][:40]}" + (f" ({c['year']})" if c.get("year") else ""),
                  "callback_data": f"mv:{c['id']}"}] for c in items[:10]]

    async def command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        ax = self.hub.aix
        if cmd == "/recs" and ON("personal_recs"):
            items = ax.recs(uid, 10)
            await self.send(chat, "🎯 בשבילך, לפי מה שאהבת:" if items else "🎯 עוד אין מספיק היסטוריה בשביל המלצות. קבלו כמה כותרים ונסו שוב.",
                            self.cards_rows(items) or None)
            return True
        if cmd == "/persona" and ON("ai_persona"):
            cur = ax.prefs(uid).get("persona", "")
            rows = [[{"text": ("✅ " if k == cur else "") + v[0], "callback_data": f"ax:ps:{k or '-'}"}] for k, v in PERSONAS.items()]
            await self.send(chat, "🎭 באיזה סגנון העוזר יענה לך?", rows)
            return True
        if cmd == "/context" and ON("ai_context_length"):
            if rest.strip().isdigit():
                p = ax.set_prefs(uid, ctx=int(rest))
                await self.send(chat, f"🧠 העוזר יזכור עכשיו {p['ctx']} הודעות אחרונות.")
            else:
                await self.send(chat, f"🧠 העוזר זוכר {ax.context_len(uid)} הודעות. לשינוי: /context מספר (2-40)")
            return True
        if cmd == "/safe" and ON("ai_safe_mode"):
            want = rest.strip().lower()
            if want in ("on", "off", "כן", "לא", "הפעלה", "כיבוי"):
                ax.set_prefs(uid, safe=want in ("on", "כן", "הפעלה"))
            await self.send(chat, f"🛡 מצב בטוח: {'פעיל' if ax.safe_for(uid) else 'כבוי'}. לשינוי: /safe on או /safe off")
            return True
        if cmd == "/tip" and ON("ai_daily_tip"):
            await self.send(chat, "💡 " + ax.tip())
            return True
        if cmd == "/trivia" and ON("ai_trivia"):
            try:
                q = await ax.trivia(uid)
            except Exception as e:  # noqa: BLE001
                await self.send(chat, f"⚠️ {e}")
                return True
            rows = [[{"text": o[:50], "callback_data": f"ax:tv:{q['id']}:{i}"}] for i, o in enumerate(q["options"])]
            await self.send(chat, "🎲 " + q["question"], rows)
            return True
        if cmd == "/exportchat" and ON("ai_chat_export"):
            text = ax.export(uid)
            await self.hub.tg.send_document_bytes(chat, "chat.txt", text.encode("utf-8"), caption="💬 השיחה שלך עם העוזר")
            return True
        if cmd == "/prompts" and ON("ai_prompt_library"):
            ps = ax.prompts(uid)
            rows = [[{"text": "▶️ " + p["name"][:40], "callback_data": f"ax:pr:{p['id']}"}, {"text": "🗑", "callback_data": f"ax:pd:{p['id']}"}] for p in ps]
            await self.send(chat, "📝 הפרומפטים השמורים שלך:" if ps else "📝 אין פרומפטים שמורים.", rows or None)
            await self.send(chat, "לשמירה: /saveprompt שם | הטקסט")
            return True
        if cmd == "/saveprompt" and ON("ai_prompt_library"):
            name, _, text = rest.partition("|")
            try:
                ax.save_prompt(uid, name, text)
                await self.send(chat, "✅ נשמר. /prompts")
            except ValueError as e:
                await self.send(chat, f"⚠️ {e}\nשימוש: /saveprompt שם | הטקסט")
            return True
        if cmd in ("/digest", "/myweek") and ON("weekly_digest" if cmd == "/digest" else "ai_user_weekly"):
            kind = "weekly_digest" if cmd == "/digest" else "ai_user_weekly"
            now = ax.optin(uid, kind, not ax.optin(uid, kind))
            label = "סיכום שבועי של מה שנוסף" if cmd == "/digest" else "סיכום אישי של השבוע שלך"
            await self.send(chat, f"{'✅' if now else '🔕'} {label}: {'נשלח אליך כל יום ראשון בערב' if now else 'כבוי'}. ללחוץ שוב: {cmd}")
            return True
        if cmd == "/find" and ON("ai_chat_search"):
            if not rest.strip():
                await self.send(chat, "שימוש: /find משהו כמו סרט X אבל מצחיק")
                return True
            try:
                r = await ax.chat_search(uid, rest.strip())
            except Exception as e:  # noqa: BLE001
                await self.send(chat, f"⚠️ {e}")
                return True
            await self.send(chat, f"🧠 מצאתי {len(r['items'])} כותרים:" if r["items"] else "🧠 לא מצאתי משהו שמתאים בספרייה.", self.cards_rows(r["items"]) or None)
            return True
        if cmd == "/compare" and ON("ai_compare_titles"):
            a, _, b = rest.partition("|")
            ha = self.hub.movies.search(a.strip(), 1) if a.strip() else []
            hb = self.hub.movies.search(b.strip(), 1) if b.strip() else []
            if not ha or not hb:
                await self.send(chat, "שימוש: /compare שם ראשון | שם שני (שניהם מהספרייה)")
                return True
            try:
                text = await ax.compare(ha[0]["id"], hb[0]["id"])
            except Exception as e:  # noqa: BLE001
                text = f"⚠️ {e}"
            await self.send(chat, f"⚖️ {ha[0]['title']} מול {hb[0]['title']}\n\n{text}")
            return True
        if cmd == "/aitools" and self.hub.is_admin(uid):
            rows = []
            for key, kind, label in (("ai_name_fixer", "name", "🔤 תיקון שמות"), ("ai_genre_fixer", "genre", "🏷️ השלמת ז'אנרים"),
                                     ("ai_kids_classify", "kids", "🧸 סיווג לילדים"), ("ai_song_fixer", "song", "🎵 תיקון שמות שירים"),
                                     ("ai_mood_tags", "mood", "🎭 תיוג מצבי רוח")):
                if ON(key):
                    rows.append([{"text": label, "callback_data": f"ax:fix:{kind}"}])
            n = len(ax.suggestions())
            if n:
                rows.append([{"text": f"📋 הצעות לאישור ({n})", "callback_data": "ax:sg"}])
            await self.send(chat, "🧠 כלי AI לקטלוג:" if rows else "כל כלי ה-AI לקטלוג כבויים.", rows or None)
            return True
        return False

    async def show_suggestion(self, chat: int) -> None:
        s = self.hub.aix.suggestions()
        if not s:
            await self.send(chat, "📋 אין הצעות שממתינות.")
            return
        x = s[0]
        label = {"name": "🔤 שם", "genre": "🏷️ ז'אנר", "kids": "🧸 גיל", "song": "🎵 שיר"}.get(x["kind"], x["kind"])
        val = x["value"] if x["kind"] != "genre" else x["old"]
        old = x["old"] if x["kind"] != "genre" else ""
        await self.send(chat, f"{label} (#{x['ref']}) · {len(s)} ממתינות\n" + (f"היה: {html.escape(old)}\n" if old else "") + f"מוצע: {html.escape(str(val))}",
                        [[{"text": "✅ אישור", "callback_data": f"ax:ok:{x['id']}"}, {"text": "❌ דחייה", "callback_data": f"ax:no:{x['id']}"}]])

    async def callback(self, uid: int, chat: int, data: str, cb_id: str) -> bool:
        if not data.startswith("ax:"):
            return False
        ax, p, toast = self.hub.aix, data.split(":"), ""
        try:
            if p[1] == "t" and p[2].isdigit():
                mid = int(p[2])
                rows = [[{"text": lbl, "callback_data": f"ax:k:{mid}:{k}"}] for k, lbl in TITLE_BTNS if ON(ax.KINDS[k][0])]
                if ON("ai_compare_titles"):
                    rows.append([{"text": "⚖️ השוואה: /compare שם | שם", "callback_data": "ax:noop"}])
                await self.send(chat, "🧠 מה לספר על הכותר?", rows)
            elif p[1] == "k" and len(p) == 4:
                if p[3] == "ending":
                    await self.send(chat, "⚠️ זה מגלה את הסוף.", [[{"text": "🔚 כן, להסביר", "callback_data": f"ax:K:{p[2]}:ending"}]])
                else:
                    await self.send(chat, "🧠 " + await ax.title_text(int(p[2]), p[3]))
            elif p[1] == "K" and len(p) == 4:
                await self.send(chat, "🔚 " + await ax.title_text(int(p[2]), p[3]))
            elif p[1] == "ps":
                ax.set_prefs(uid, persona="" if p[2] == "-" else p[2])
                toast = "✅ נשמר"
            elif p[1] == "tv" and len(p) == 4:
                r = ax.trivia_answer(uid, int(p[2]), int(p[3]))
                await self.send(chat, ("🎉 נכון!" if r["ok"] else f"❌ התשובה: {r['answer']}") + f"\nניקוד: {r['score']}/{r['played']}",
                                [[{"text": "🎬 לכותר", "callback_data": f"mv:{r['movie_id']}"}, {"text": "🎲 עוד שאלה", "callback_data": "ax:tq"}]])
            elif p[1] == "tq":
                await self.command(uid, chat, "/trivia", "")
            elif p[1] == "pr" and p[2].isdigit():
                pr = next((x for x in ax.prompts(uid) if x["id"] == int(p[2])), None)
                if pr:
                    await self.bot.ai(uid, chat, pr["text"])
            elif p[1] == "pd" and p[2].isdigit():
                ax.del_prompt(uid, int(p[2]))
                toast = "🗑 נמחק"
            elif p[1] == "fix" and self.hub.is_admin(uid):
                fn = {"name": ax.fix_names, "genre": ax.fix_genres, "kids": ax.kids_classify, "song": ax.fix_songs, "mood": ax.tag_moods}[p[2]]
                await self.send(chat, "🧠 עובד על זה…")
                n = await fn(25)
                await self.send(chat, f"✅ {n} " + ("תגיות נוספו." if p[2] == "mood" else "הצעות חדשות."),
                                [[{"text": "📋 לאישור", "callback_data": "ax:sg"}]] if n and p[2] != "mood" else None)
            elif p[1] == "sg" and self.hub.is_admin(uid):
                await self.show_suggestion(chat)
            elif p[1] in ("ok", "no") and self.hub.is_admin(uid):
                ax.decide(int(p[2]), p[1] == "ok", uid)
                toast = "✅ אושר" if p[1] == "ok" else "❌ נדחה"
                await self.show_suggestion(chat)
        except Exception as e:  # noqa: BLE001
            toast = f"⚠️ {e}"
        try:
            await self.hub.tg.call("answerCallbackQuery", callback_query_id=cb_id, text=str(toast)[:180])
        except Exception:  # noqa: BLE001
            pass
        return True


def register_entries() -> None:
    from .registry.surfaces import cmd, register_feature
    register_feature("personal_recs", bot=[cmd("recs", "🎯 המלצות בשבילי", order=60)])
    register_feature("ai_persona", bot=[cmd("persona", "🎭 סגנון העוזר", order=61)])
    register_feature("ai_context_length", bot=[cmd("context", "🧠 כמה העוזר זוכר", order=62)])
    register_feature("ai_safe_mode", bot=[cmd("safe", "🛡 מצב בטוח", order=63)])
    register_feature("ai_daily_tip", bot=[cmd("tip", "💡 טיפ", order=64)])
    register_feature("ai_trivia", bot=[cmd("trivia", "🎲 חידון", order=65)])
    register_feature("ai_chat_export", bot=[cmd("exportchat", "💬 ייצוא השיחה", order=66)])
    register_feature("ai_prompt_library", bot=[cmd("prompts", "📝 הפרומפטים שלי", order=67)])
    register_feature("weekly_digest", bot=[cmd("digest", "🗞 סיכום שבועי", order=68)])
    register_feature("ai_user_weekly", bot=[cmd("myweek", "📅 השבוע שלי", order=69)])
    register_feature("ai_chat_search", bot=[cmd("find", "🧠 חיפוש במילים חופשיות", order=70)])
    register_feature("ai_compare_titles", bot=[cmd("compare", "⚖️ השוואת שני כותרים", order=71)])


__all__ = ["AIXBot", "register_entries", "MOODS"]
