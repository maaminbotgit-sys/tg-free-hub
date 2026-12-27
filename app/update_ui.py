"""Updating the bot from the chat: send the zip, press install. Admins only."""
import asyncio
import logging
import re
import time

from . import features as _f
from .telegram import TGError
from .updater import UpdateError

log = logging.getLogger("update.ui")
ZIP_NAME = re.compile(r"^tg[-_ ]?free[-_ ]?hub.*\.zip$", re.I)


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


class UpdateUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.tg = hub.tg
        self._tasks: set[asyncio.Task] = set()

    @property
    def up(self):
        return self.hub.updater

    @staticmethod
    def is_update_file(m: dict) -> bool:
        d = m.get("document") or {}
        caption = (m.get("caption") or "").strip().lower()
        return bool(d) and (bool(ZIP_NAME.match(d.get("file_name", ""))) or caption.startswith("/update"))

    async def say(self, chat: int, text: str, rows=None):
        kw = {"reply_markup": {"inline_keyboard": rows}} if rows else {}
        return await self.bot._send(chat, text, **kw)          # an answer to a button: a screen (edited in place)

    async def screen(self, chat: int) -> None:
        s = self.up.status()
        lines = [f"⬆️ עדכון גרסה\n\nגרסה פעילה: {s['version']}" +
                 (" (הותקנה מהבוט)" if s["from_release"] else " (מהשרת)")]
        if s["installed"]:
            lines.append("גרסאות ששמורות בבוט: " + ", ".join(s["installed"][:5]))
        if s["supported"]:
            lines.append("\nכדי לעדכן: שלח לי את קובץ ה-zip של הגרסה החדשה (למשל tg-free-hub (2.2.1).zip). "
                         "אבדוק אותו, אריץ את הבדיקות ואעבור לגרסה החדשה. אם היא לא תעלה, אחזור לבד לגרסה הנוכחית "
                         "ואכתוב לך למה.")
        else:
            lines.append("\n" + self.up_hint())
        rows = []
        if s["supported"] and s["can_go_back"]:
            rows.append([_b(f"↩️ חזרה לגרסה {s['back_to']}", "up:back")])
        await self.say(chat, "\n".join(lines), rows or None)

    def up_hint(self) -> str:
        from .updater import SERVER_HINT
        return SERVER_HINT

    async def received(self, uid: int, chat: int, m: dict) -> None:
        d = m["document"]
        if d.get("file_size", 0) > 20 * 2**20:
            await self.say(chat, "❌ הקובץ גדול מ-20MB. טלגרם לא מאפשרת לבוט להוריד קובץ גדול יותר.")
            return
        data = await self.tg.download(d["file_id"])
        try:
            info = await asyncio.to_thread(self.up.inspect, data)
        except UpdateError as e:
            await self.say(chat, f"❌ {e}")
            return
        self.up.pending[uid] = {"info": info, "at": time.time()}
        arrow = {"newer": "גרסה חדשה", "same": "אותה גרסה (התקנה מחדש)", "older": "⚠️ גרסה ישנה יותר"}[info["direction"]]
        text = (f"📦 קיבלתי עדכון: {info['current']} → {info['version']} ({arrow})\n"
                f"קבצים: {info['files']}" + (f" · חבילות חדשות: {', '.join(info['new_reqs'][:5])}" if info["new_reqs"] else ""))
        if not self.up.supported():
            await self.say(chat, text + "\n\n" + self.up_hint())
            return
        if not self.up.launcher_ok():
            from .updater import LAUNCHER_HINT
            await self.say(chat, text + "\n\n⚠️ " + LAUNCHER_HINT)
            return
        text += ("\n\nמה יקרה: אבדוק שהקוד החדש נטען" + (", אריץ את הבדיקות שלו" if info["tests"] else "") +
                 " ואעבור אליו. אם הגרסה לא תעלה, אחזור לבד לגרסה הנוכחית ואכתוב לך למה.")
        from . import features
        rows = [[_b("✅ בדוק והתקן", "up:go"), _b("❌ ביטול", "up:no")]]
        if features.on("dry_run_updates"):                          # wave 8: check without installing
            rows.insert(0, [_b("🧪 בדיקה בלבד (בלי להתקין)", "up:dry")])
        await self.say(chat, text, rows)

    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        action = data.split(":", 1)[1]
        if action == "no":
            self.up.pending.pop(uid, None)
            await self.say(chat, "בוטל. לא שיניתי כלום.")
            return ""
        if action == "back":
            try:
                v = self.up.rollback(chat)
            except UpdateError as e:
                await self.say(chat, f"❌ {e}")
                return "לא בוצע"
            await self.say(chat, f"↩️ חוזר לגרסה {v}. אחזור תוך כחצי דקה.")
            return "חוזר"
        if action == "dry":
            p = self.up.pending.get(uid)
            if not p or time.time() - p["at"] > 3600:
                return "אין עדכון שמחכה. שלח את קובץ ה-zip שוב."

            async def go():
                try:
                    r = await self.up.dry_run(p["info"], progress=lambda t: self.say(chat, t))
                except UpdateError as e:
                    return await self.say(chat, f"❌ {e}")
                lines = [f"🧪 בדיקה של {p['info']['version']} הסתיימה (לא הותקן כלום):", ("✅ הקוד נטען" if r["loads"] else "❌ הקוד לא נטען: " + r["load_output"])]
                if r["tests"] is not None:
                    lines.append(("✅ " if r["tests"] else "❌ ") + (r["summary"] or ("הבדיקות עברו" if r["tests"] else "בדיקות נכשלו")))
                    if r.get("output"):
                        lines.append(r["output"][-600:])
                await self.say(chat, "\n".join(lines), [[_b("✅ להתקין עכשיו", "up:go"), _b("❌ ביטול", "up:no")]] if r["loads"] else None)
            self._spawn(chat, go())
            return "בודק"
        if action in ("go", "force"):
            p = self.up.pending.get(uid)
            if not p or time.time() - p["at"] > 3600:
                return "אין עדכון שמחכה. שלח את קובץ ה-zip שוב."
            self._spawn(chat, self._install(uid, chat, p["info"], force=action == "force"))
            return "מתחיל"
        return ""

    def _spawn(self, chat: int, coro) -> None:
        async def guard():
            try:
                await coro
            except UpdateError as e:
                await self.say(chat, f"❌ {e}")
            except TGError as e:
                log.warning("update ui: %s", e)
            except Exception as e:  # noqa: BLE001
                log.exception("update crashed")
                await self.hub.monitor.report(e, "עדכון גרסה מהבוט")
                await self.say(chat, "❌ העדכון נכשל בגלל שגיאה פנימית. הבוט ממשיך בגרסה הנוכחית.")
        t = asyncio.create_task(guard())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _install(self, uid: int, chat: int, info: dict, force: bool) -> None:
        jobs = getattr(self.hub, "jobs", None)
        if jobs is not None and hasattr(jobs, "start_task"):       # 2.51.1: in the background, in 📋 המשימות שלי
            ver = str(info.get("version") or "")

            async def body(say):
                res = await self.up.install(chat, info=info, progress=say, force=force)
                await self._after_install(uid, chat, res)
                return ("⚠️ חלק מהבדיקות נכשלו, אז הגרסה לא הותקנה. הפרטים בהודעה." if res.get("tests_failed") else
                        "✅ הותקנה. הבוט עולה מחדש עם הגרסה החדשה.")
            jobs.start_task(uid, "update", f"גרסה {ver}".strip(), body)
            await self.say(chat, f"⬆️ העדכון{(' לגרסה ' + ver) if ver else ''} רץ ברקע. ההתקדמות ב-📋 המשימות שלי. "
                                 "בסוף הבוט עולה מחדש לבד, או מודיע אם משהו נכשל.")
            return
        mid = None
        try:
            m = await self.tg.send_message(chat, "⏳ מתחיל…")
            mid = (m or {}).get("message_id")
        except TGError:
            pass

        async def progress(text: str):
            if mid:
                try:
                    await self.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text)
                    return
                except TGError:
                    pass
            await self.tg.send_message(chat, text)
        res = await self.up.install(chat, info=info, progress=progress, force=force)
        await self._after_install(uid, chat, res)

    async def _after_install(self, uid: int, chat: int, res: dict) -> None:
        if res.get("tests_failed"):
            await self.say(chat, "⚠️ חלק מהבדיקות של הגרסה החדשה נכשלו, אז עוד לא עברתי אליה. הבוט ממשיך כרגיל.\n"
                                 + (res.get("summary") or "") + "\n\n" + res["output"][-900:],
                           [[_b("⚠️ התקן בכל זאת", "up:force"), _b("❌ ביטול", "up:no")]] if not _f.on("auto_tests_on_update") else
                           [[_b("❌ ביטול", "up:no")]])
            return
        self.up.pending.pop(uid, None)
