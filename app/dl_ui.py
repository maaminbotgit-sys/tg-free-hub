"""Downloads from links in the bot chat: the quality / format buttons, and the user's defaults (/dlprefs)."""
import secrets
import time

from . import prefs as P
from .jobs import JobError
from .media.common import MediaError
from .telegram import TGError


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def parse_args(words: list[str]) -> dict:
    """/dl link [audio|mp3|m4a|opus] [360|480|720|1080|best] [128|192|320]"""
    out: dict = {}
    for w in (x.lower().rstrip("pk") for x in words):
        if w in ("audio", "שמע", "mp3", "m4a", "opus"):
            out["audio"] = True
            if w in P.AUDIO_FORMATS:
                out["fmt"] = w
        elif w in ("360", "480", "720", "1080", "best"):
            out["quality"] = w
        elif w.isdigit() and int(w) in P.BITRATES:
            out["bitrate"] = int(w)
    return out


class DownloadUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.links: dict[str, tuple[int, str, float]] = {}

    async def say(self, chat: int, text: str, rows=None):
        return await self.bot._send(chat, text, **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))

    def _keep(self, uid: int, url: str) -> str:
        now = time.time()
        for k in [k for k, v in self.links.items() if now - v[2] > 3600]:
            self.links.pop(k, None)
        tok = secrets.token_urlsafe(6)
        self.links[tok] = (uid, url, now)
        return tok

    def choice_rows(self, uid: int, tok: str) -> list:
        p = P.get(self.hub, uid)
        qs = P.allowed_qualities(self.hub, uid)
        vids = [_b(("✅ " if q == p["video"] else "") + P.QUALITY_HE[q], f"dl:{tok}:v:{q}") for q in qs]
        rows = [vids[i:i + 3] for i in range(0, len(vids), 3)]
        rows.append([_b(("✅ " if f == p["audio"] else "") + "🎵 " + P.audio_label(f, p["bitrate"]), f"dl:{tok}:a:{f}")
                     for f in P.AUDIO_FORMATS])
        rows.append([_b("⚙️ ברירת המחדל שלי", "dp:open")])
        return rows

    async def ask_or_start(self, uid: int, chat: int, url: str, opts: dict | None = None) -> None:
        opts = opts or {}
        p = P.get(self.hub, uid)
        if p["ask"] and not opts:
            tok = self._keep(uid, url)
            return await self.say(chat, "⬇️ באיזו איכות להוריד?\nוידאו, או שמע בלבד:", self.choice_rows(uid, tok))
        await self.start(uid, chat, url, **opts)

    async def start(self, uid: int, chat: int, url: str, audio: bool = False, quality: str | None = None,
                    fmt: str | None = None, bitrate: int | None = None) -> None:
        try:
            job = self.hub.jobs.start_download(uid, url, audio=audio, quality=quality, fmt=fmt, bitrate=bitrate)
        except (JobError, MediaError) as e:
            return await self.say(chat, f"❌ {e}")
        p = P.get(self.hub, uid)
        if audio:
            what = P.audio_label(fmt or p["audio"], bitrate or p["bitrate"])
        else:
            what = P.QUALITY_HE[P.cap_quality(self.hub, uid, quality)]
            if quality and quality != P.cap_quality(self.hub, uid, quality):
                what += f" (המנהל הגביל עד {P.QUALITY_HE[P.allowed_qualities(self.hub, uid)[-1]]})"
        await self.say(chat, f"✅ משימה #{job.id} התקבלה ({what}). אעדכן כשתסתיים.",
                       [[_b("📋 המשימות שלי", "m:jobs"), _b("⚙️ איכות ופורמט", "dp:open")]])

    # ------------------------------------------------------------------ defaults
    def prefs_text(self, uid: int) -> str:
        p = P.get(self.hub, uid)
        top = P.QUALITY_HE[P.allowed_qualities(self.hub, uid)[-1]]
        return ("⚙️ ברירת המחדל להורדות\n\n"
                f"🎬 וידאו: {P.QUALITY_HE[p['video']]}" + ("" if self.hub.is_admin(uid) else f" (אצלך עד {top})") + "\n"
                f"🎵 שמע: {P.audio_label(p['audio'], p['bitrate'])} · {P.AUDIO_NOTE[p['audio']]}\n"
                f"❓ לשאול לפני כל הורדה: {'כן' if p['ask'] else 'לא, להוריד ישר'}\n\n"
                "המקור של השמע ביוטיוב הוא בערך 128–160kbps, אז MP3 ב-320 לא יישמע טוב יותר, רק ישקול יותר. "
                "ההגדרות האלה חלות גם על הורדת שירים בנגן המוזיקה.")

    def prefs_rows(self, uid: int) -> list:
        p = P.get(self.hub, uid)
        rows = [[_b(f"🎬 וידאו: {P.QUALITY_HE[p['video']]} ⟲", "dp:v")],
                [_b(f"🎵 פורמט שמע: {P.AUDIO_HE[p['audio']]} ⟲", "dp:a")]]
        if p["audio"] == "mp3":
            rows.append([_b(f"📶 איכות MP3: {p['bitrate']} ⟲", "dp:b")])
        rows.append([_b(("✅" if p["ask"] else "⬜") + " לשאול לפני כל הורדה", "dp:ask")])
        return rows

    async def prefs_screen(self, uid: int, chat: int, edit_id: int | None = None) -> None:
        text, kb = self.prefs_text(uid), {"inline_keyboard": self.prefs_rows(uid)}
        if edit_id:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=edit_id, text=text, reply_markup=kb)
                return
            except TGError:
                pass
        await self.bot._send(chat, text, reply_markup=kb)

    @staticmethod
    def _next(seq, cur):
        seq = list(seq)
        return seq[(seq.index(cur) + 1) % len(seq)] if cur in seq else seq[0]

    async def on_callback(self, uid: int, chat: int, data: str, msg_id: int | None) -> str:
        parts = data.split(":")
        if parts[0] == "dp":
            p = P.get(self.hub, uid)
            act = parts[1] if len(parts) > 1 else "open"
            if act == "v":
                P.set_(self.hub, uid, video=self._next(P.allowed_qualities(self.hub, uid), p["video"]))
            elif act == "a":
                P.set_(self.hub, uid, audio=self._next(P.AUDIO_FORMATS, p["audio"]))
            elif act == "b":
                P.set_(self.hub, uid, bitrate=self._next(P.BITRATES, p["bitrate"]))
            elif act == "ask":
                P.set_(self.hub, uid, ask=not p["ask"])
            await self.prefs_screen(uid, chat, msg_id if act != "open" else None)
            return "עודכן" if act != "open" else ""
        # dl:<token>:v:<quality> | dl:<token>:a:<format>
        if len(parts) < 4:
            return ""
        got = self.links.get(parts[1])
        if not got or got[0] != uid:
            await self.say(chat, "הבחירה הזו כבר לא בתוקף. שלחו את הקישור שוב.")
            return "פג תוקף"
        self.links.pop(parts[1], None)
        _, url, _ = got
        if msg_id:
            try:
                await self.hub.tg.call("editMessageReplyMarkup", chat_id=chat, message_id=msg_id,
                                       reply_markup={"inline_keyboard": []})
            except TGError:
                pass
        if parts[2] == "v":
            await self.start(uid, chat, url, quality=parts[3])
        else:
            await self.start(uid, chat, url, audio=True, fmt=parts[3])
        return "מתחיל"
